"""Records the file, exec and fork events of a run's container with eBPF.

The recorder is bpftrace running file_events.bt in its own privileged container next to the agent's,
filtered to the agent container's cgroup. Its raw lines are the run's record. The trajectory
analysis links them to the commands of commands.jsonl.
"""

from __future__ import annotations

import hashlib
import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import IO

from models import FileEventsInfo

logger = logging.getLogger(__name__)

ASSETS_DIR = Path(__file__).parent
ASSET_NAMES = ("Dockerfile", "file_events.bt")
IMAGE = "ebpf-recorder"
CGROUP_ROOT = Path("/sys/fs/cgroup")

RAW_BASENAME = "file_events.raw.tsv"
LOG_BASENAME = "file_events.recorder.log"

ATTACH_TIMEOUT_SECONDS = 60.0
STOP_TIMEOUT_SECONDS = 30.0
BUILD_TIMEOUT_SECONDS = 1800.0
DOCKER_TIMEOUT_SECONDS = 60.0
# How many distinct process, file and mode keys the filtered recorder remembers. Past this, repeats
# are printed again. Kept below the script's max_map_keys.
MAP_CAP = 500_000

# The ring buffer between the probes and bpftrace. bpftrace 0.25 sizes it from free memory, at
# most 16 MiB, which dropped events in bursts. Four times that holds longer bursts and stays small
# next to a host that runs agent containers. bpftrace drops and counts events that do not fit.
RING_BUFFER_BYTES = 64 * 1024 * 1024

# Raw line kinds of a file open or a program run. The other kinds are fork and clock.
FILE_KINDS = ("open_write", "open_read", "open_exec")


def image_tag(assets_dir: Path = ASSETS_DIR) -> str:
	"""The recorder image, tagged by its script and Dockerfile so a change rebuilds it."""
	digest = hashlib.sha256()
	for name in ASSET_NAMES:
		digest.update(name.encode() + b"\0" + (assets_dir / name).read_bytes() + b"\0")
	return f"{IMAGE}:{digest.hexdigest()[:12]}"


def ensure_image(tag: str, *, log: Path, assets_dir: Path = ASSETS_DIR) -> None:
	"""Builds the recorder image from the packaged assets unless Docker has it."""
	inspect = subprocess.run(
		["docker", "image", "inspect", tag],
		capture_output=True,
		check=False,
		timeout=DOCKER_TIMEOUT_SECONDS,
	)
	if inspect.returncode == 0:
		return
	logger.info("building the eBPF recorder image %s (first use)", tag)
	log.parent.mkdir(parents=True, exist_ok=True)
	with log.open("a", encoding="utf-8") as handle:
		handle.write(f"\nbuilding the eBPF recorder image {tag} from {assets_dir}\n")
		handle.flush()
		result = subprocess.run(
			["docker", "build", "-t", tag, str(assets_dir)],
			stdin=subprocess.DEVNULL,
			stdout=handle,
			stderr=subprocess.STDOUT,
			check=False,
			timeout=BUILD_TIMEOUT_SECONDS,
		)
	if result.returncode != 0:
		raise RuntimeError(f"docker build of {tag} failed (exit {result.returncode}); see {log}")


def container_id(name: str) -> str:
	"""The full id of a container, from its name or a short id."""
	result = subprocess.run(
		["docker", "inspect", "--format", "{{.Id}}", name],
		capture_output=True,
		text=True,
		check=True,
		timeout=DOCKER_TIMEOUT_SECONDS,
	)
	return result.stdout.strip()


def cgroup_id(full_id: str, root: Path = CGROUP_ROOT) -> int:
	"""The cgroup v2 id of a container, which is the inode of its scope directory."""
	# Docker with the systemd cgroup driver. The cgroupfs driver uses docker/<id>.
	for scope in (root / "system.slice" / f"docker-{full_id}.scope", root / "docker" / full_id):
		if scope.is_dir():
			return scope.stat().st_ino
	raise FileNotFoundError(f"no cgroup v2 directory for container {full_id} under {root}")


def header_lines(mode: str, map_cap: int) -> str:
	"""Returns the raw record's first lines.

	They hold the wall and monotonic ns at start, then how the recorder filters.
	"""
	return f"clock\t{time.time_ns()}\t{time.monotonic_ns()}\nmode\t{mode}\t{map_cap}\n"


def lost_line(log_path: Path) -> str:
	"""Returns the raw record's last line, the events bpftrace reported lost on stderr."""
	try:
		lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
	except OSError:
		lines = []
	lost = sum(int(line.split()[1]) for line in lines if line.startswith("Lost "))
	return f"lost\t{lost}\n"


def recorder_name(cgroup: int) -> str:
	return f"trace-{cgroup}"


def ring_buffer_pages(page_size: int | None = None) -> int:
	"""The ring buffer size in pages, a power of two as the kernel requires.

	The recorder shares the host kernel, so the host's page size is the one bpftrace uses.
	"""
	size = page_size or os.sysconf("SC_PAGE_SIZE")
	return max(1, RING_BUFFER_BYTES // size)


def recorder_command(cgroup: int, image: str, mode: str, map_cap: int) -> list[str]:
	"""The docker run command for the recorder. tracefs is mounted for the tracepoints.

	BPFTRACE_PERF_RB_PAGES sets the ring buffer size in pages, which bpftrace 0.25 reads from the
	environment as the perf_rb_pages config.
	"""
	return [
		*("docker", "run", "--rm", "--name", recorder_name(cgroup)),
		*("--privileged", "--pid=host"),
		*("-v", "/sys/kernel/tracing:/sys/kernel/tracing"),
		*("-e", f"BPFTRACE_PERF_RB_PAGES={ring_buffer_pages()}"),
		*(image, str(cgroup), mode, str(map_cap)),
	]


class FileEventsRecorder:
	"""One recorder container. It starts, waits until its probes attach, and stops."""

	def __init__(
		self,
		raw_path: Path,
		*,
		log_path: Path | None = None,
		build_log: Path | None = None,
		assets_dir: Path = ASSETS_DIR,
		mode: str = "filtered",
		map_cap: int = MAP_CAP,
	) -> None:
		self.raw_path = raw_path
		# The mode passed to the bpftrace script, filtered or all. With off, no recorder starts.
		self.mode = mode
		self.map_cap = map_cap
		self.log_path = log_path or raw_path.with_name(LOG_BASENAME)
		self.build_log = build_log or self.log_path
		self.assets_dir = assets_dir
		self.name: str | None = None
		self._process: subprocess.Popen[str] | None = None
		self._raw: IO[str] | None = None
		self._reader: threading.Thread | None = None
		self._attached = threading.Event()

	def start(self, container: str, *, timeout: float = ATTACH_TIMEOUT_SECONDS) -> None:
		"""Starts recording container. Raises unless the probes attach in time."""
		tag = image_tag(self.assets_dir)
		ensure_image(tag, log=self.build_log, assets_dir=self.assets_dir)
		cgroup = cgroup_id(container_id(container))
		self.name = recorder_name(cgroup)
		self.raw_path.parent.mkdir(parents=True, exist_ok=True)
		self._raw = self.raw_path.open("w", encoding="utf-8")
		self._raw.write(header_lines(self.mode, self.map_cap))
		self._raw.flush()
		self._process = subprocess.Popen(
			recorder_command(cgroup, tag, self.mode, self.map_cap),
			stdin=subprocess.DEVNULL,
			stdout=self._raw,
			stderr=subprocess.PIPE,
			text=True,
			errors="replace",
		)
		self._reader = threading.Thread(
			target=self._read_log, args=(self._process.stderr,), daemon=True
		)
		self._reader.start()
		deadline = time.monotonic() + timeout
		while not self._attached.wait(0.1):
			if self._process.poll() is not None:
				self._reader.join(timeout=2)
				raise RuntimeError(
					f"the recorder exited ({self._process.returncode}) before attaching: "
					f"{self._log_tail()}"
				)
			if time.monotonic() > deadline:
				raise TimeoutError(
					f"the recorder did not attach within {timeout:.0f} s: {self._log_tail()}"
				)

	def _read_log(self, stream: IO[str] | None) -> None:
		# bpftrace prints Attached N probes on stderr, or Attaching N probes... in older versions.
		if stream is None:
			return
		with self.log_path.open("a", encoding="utf-8") as log:
			for line in stream:
				log.write(line)
				log.flush()
				if line.startswith(("Attached ", "Attaching ")):
					self._attached.set()

	def _log_tail(self) -> str:
		try:
			text = self.log_path.read_text(encoding="utf-8", errors="replace").strip()
		except OSError:
			return "(no recorder log)"
		return text[-1000:] or "(the recorder printed nothing)"

	def saw_exec(self, *, timeout: float = 5.0) -> bool:
		"""Whether the raw file has an exec inside the container yet."""
		deadline = time.monotonic() + timeout
		while True:
			try:
				with self.raw_path.open(encoding="utf-8", errors="replace") as handle:
					for line in handle:
						fields = line.split("\t", 4)
						if fields[0] == "open_exec" and len(fields) > 3 and fields[3] != "0":
							return True
			except OSError:
				pass
			if time.monotonic() > deadline:
				return False
			time.sleep(0.1)

	def stop(self, *, timeout: float = STOP_TIMEOUT_SECONDS) -> None:
		"""Sends SIGINT so bpftrace flushes and reports lost events, then kills and removes the
		container.
		"""
		process = self._process
		try:
			if process is not None:
				if (code := process.poll()) is not None:
					raise RuntimeError(f"the recorder exited ({code}) before stop")
				# docker run proxies the signal to bpftrace.
				process.send_signal(signal.SIGINT)
				try:
					code = process.wait(timeout=timeout)
				except subprocess.TimeoutExpired as exc:
					process.kill()
					process.wait(timeout=10)
					raise RuntimeError("the recorder timed out during shutdown") from exc
				if code != 0:
					raise RuntimeError(f"the recorder exited ({code}) during shutdown")
		finally:
			if self.name is not None:
				subprocess.run(
					["docker", "rm", "-f", self.name],
					capture_output=True,
					check=False,
					timeout=DOCKER_TIMEOUT_SECONDS,
				)
			if self._reader is not None:
				self._reader.join(timeout=5)
			if self._raw is not None:
				self._raw.close()
			self._process = None
			self.name = None
		if process is not None and self._raw is not None:
			with self.raw_path.open("a", encoding="utf-8") as raw:
				raw.write(lost_line(self.log_path))

	def summary(self) -> FileEventsInfo:
		"""What the stopped recorder wrote, counted from its raw file and log."""
		return summarize(self.raw_path)


def summarize(raw_path: Path) -> FileEventsInfo:
	"""File and exec events of a raw file, and the events it records as lost."""
	with raw_path.open(encoding="utf-8", errors="replace") as handle:
		_, events, lost = parse(handle)
	files = sum(1 for fields in events if fields[0] != "fork")
	return FileEventsInfo(status="recorded", raw_path=str(raw_path), events=files, lost=lost)


def parse(lines: Iterable[str]) -> tuple[tuple[int, int] | None, list[list[str]], int]:
	"""Returns the wall and monotonic ns at start, the event fields and the lost events of a raw file."""
	clock, events, lost = None, [], 0
	for line in lines:
		line = line.rstrip("\n")
		kind = line.split("\t", 1)[0]
		if kind in FILE_KINDS:
			# The path is the last field and may hold a tab, so split off five fields only.
			fields = line.split("\t", 5)
			if len(fields) == 6:
				events.append(fields)
		elif kind == "fork":
			fields = line.split("\t")
			if len(fields) == 8:
				events.append(fields)
		elif kind == "clock":
			fields = line.split("\t")
			clock = int(fields[1]), int(fields[2])
		elif kind == "lost":
			lost += int(line.split("\t")[1])
	return clock, events, lost
