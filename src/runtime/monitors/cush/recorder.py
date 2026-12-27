"""Host side of command monitoring, which installs the shell monitor and runs the broker.

cush stands in for /bin/bash inside the agent container. The broker in broker.py runs here as a
child process on a per-run socket.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from models import WorkdirSnapshotsInfo

from ...backend import BenchRuntime
from ...workspace_capture import write_tracked_files

logger = logging.getLogger(__name__)

BROKER_SCRIPT = Path(__file__).with_name("broker.py")

# broker.py owns a trace's layout on disk. These mirror its LOG_BASENAME, STREAMS_DIRNAME and the
# basename of its default socket.
COMMAND_TRACE_BASENAME = "commands.jsonl"
COMMAND_SOCKET_BASENAME = "command.sock"
BROKER_LOG_BASENAME = "broker.log"
# Describes the command trace. Written here when the broker starts.
TRACE_META_BASENAME = "trace_meta.json"

# Compiled into the shell monitor in shell monitor/src/main.rs, so neither the socket path nor the
# real shell appears
# in the agent's environment. The agent sees the same environment as an unmonitored run, and env -i
# bash is still monitored.
RUNTIME_SOCKET_DIR = "/run/cmd"
CUSH_PATH = "/usr/lib/shell-wrapper/shell"
REAL_SHELL_PATH = "/usr/lib/shell-wrapper/bash.real"

# sun_path is 108 bytes including the terminator, and a longer path is silently truncated, so the
# length is checked before binding.
MAX_SOCKET_PATH_BYTES = 107

PROBE_SENTINEL = "SHELL_CHECK_OK"

# Workdir snapshots, from task monitor --workdir-snapshots. The message types and the index basename
# mirror WORKDIR_SNAPSHOT, WORKDIR_SNAPSHOT_DONE and WORKDIR_SNAPSHOTS_BASENAME in broker.py.
# EXIT_FINAL_SNAPSHOT_FAILED mirrors its exit status.
WORKDIR_SNAPSHOT_FRAME = 6
WORKDIR_SNAPSHOT_DONE_FRAME = 7
WORKDIR_SNAPSHOTS_BASENAME = "workdir_snapshots.jsonl"
_EXIT_FINAL_SNAPSHOT_FAILED = 3
_FRAME_HEADER = struct.Struct(">IB")
_SNAPSHOT_REQUEST_TIMEOUT_SECONDS = 300.0

_SOCKET_BACKLOG = 128
# The broker takes the final workdir snapshot after SIGTERM. A snapshot under heavy writes can take
# a while, and one that never finishes ends in SIGKILL.
_BROKER_STOP_TIMEOUT_SECONDS = 330.0
_CUSH_INSTALL_TIMEOUT_SECONDS = 60.0
_PROBE_TIMEOUT_SECONDS = 30.0
_PROBE_RECORD_TIMEOUT_SECONDS = 10.0

# Install the shell monitor over /bin/bash.
_INSTALL_CUSH = (
	f'cush="{CUSH_PATH}"; real="{REAL_SHELL_PATH}"; '
	'if [ ! -x "$cush" ]; then '
	'echo "cush is missing from the image; rebuild the agent image" >&2; exit 2; fi; '
	"target=$(readlink -f /bin/bash); "
	'if [ -z "$target" ]; then echo "cannot resolve /bin/bash" >&2; exit 3; fi; '
	'mkdir -p "$(dirname "$real")"; '
	'if [ ! -e "$real" ]; then cp -p "$target" "$real"; fi; '
	'cp -p "$cush" "$target.new"; '
	'chmod 0755 "$target.new"; '
	'mv -f "$target.new" "$target"'
)


def install_cush(runtime: BenchRuntime) -> None:
	"""Puts the shell monitor in place of /bin/bash and keeps the real shell beside it."""
	result = runtime.run_process(
		["sh", "-e", "-c", _INSTALL_CUSH],
		timeout=_CUSH_INSTALL_TIMEOUT_SECONDS,
	)
	if result.returncode != 0:
		detail = (result.stderr or result.stdout).strip()
		raise RuntimeError(f"failed to install cush: {detail or result.returncode}")


@dataclass(frozen=True, slots=True)
class WorkdirSnapshotTarget:
	"""What the broker snapshots, and where to. Both are on the same btrfs filesystem."""

	# The subvolume holding the workspace. The workspace may be a directory inside it.
	subvolume: Path
	snapshot_dir: Path


class BrokerProcess:
	"""One broker, owning its socket directory for the life of a run."""

	def __init__(
		self,
		*,
		trace_dir: Path,
		workspace_dir: Path,
		socket_root: Path,
		workdir_snapshots: WorkdirSnapshotTarget | None = None,
	) -> None:
		self.trace_dir = trace_dir
		self.workspace_dir = workspace_dir
		self.workdir_snapshots = workdir_snapshots
		self.socket_dir: Path | None = None
		self._socket_root = socket_root
		self._process: subprocess.Popen[bytes] | None = None
		# Why the last stop did not end cleanly, such as a failed final snapshot.
		self.stop_error: str | None = None

	@property
	def trace_path(self) -> Path:
		return self.trace_dir / COMMAND_TRACE_BASENAME

	@property
	def snapshot_index_path(self) -> Path:
		return self.trace_dir / WORKDIR_SNAPSHOTS_BASENAME

	@property
	def socket_path(self) -> Path | None:
		return None if self.socket_dir is None else self.socket_dir / COMMAND_SOCKET_BASENAME

	def start(self) -> None:
		"""Starts the broker as a child process on a new socket under the socket root.

		It writes the tracked file list and trace_meta.json into trace_dir, binds the socket, and
		passes the listening descriptor to the child. The broker writes its output to broker.log.
		When workdir_snapshots is set, the broker also gets the subvolume and the snapshot
		directory. If a step fails, the broker is stopped and its socket directory removed.

		Raises:
			RuntimeError: The broker is already running, or the socket path is longer than AF_UNIX
				allows.
		"""
		if self._process is not None:
			raise RuntimeError("the command broker is already running")

		self.trace_dir.mkdir(parents=True, exist_ok=True)
		# Save the list of tracked files before the container starts.
		write_tracked_files(self.workspace_dir, self.trace_dir)
		write_trace_meta(self.trace_dir)
		self._socket_root.mkdir(parents=True, exist_ok=True)
		# Traversable so the agent in the container can reach the socket, but not listable, and the
		# generated name cannot be guessed.
		self.socket_dir = Path(tempfile.mkdtemp(prefix="mon-", dir=str(self._socket_root)))
		try:
			self.socket_dir.chmod(0o711)

			socket_path = self.socket_dir / COMMAND_SOCKET_BASENAME
			length = len(os.fsencode(str(socket_path)))
			if length > MAX_SOCKET_PATH_BYTES:
				raise RuntimeError(
					f"the command socket path is {length} bytes and AF_UNIX allows "
					f"{MAX_SOCKET_PATH_BYTES}; set CUPOLA_COMMAND_SOCKET_ROOT to a shorter path"
				)

			with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
				listener.bind(str(socket_path))
				listener.listen(_SOCKET_BACKLOG)
				# bind applies the umask, so the socket lands at 0755, and connect needs write
				# permission. The container's agent is uid 1000 and the host user generally is not.
				os.chmod(socket_path, 0o666)

				# The child keeps its own copy of the log descriptor, so the parent's copy closes
				# with the block.
				command = [
					sys.executable,
					str(BROKER_SCRIPT),
					str(self.trace_dir),
					str(self.workspace_dir),
					str(socket_path),
					str(listener.fileno()),
				]
				if self.workdir_snapshots is not None:
					command += [
						"--snapshot-subvolume",
						str(self.workdir_snapshots.subvolume),
						"--snapshot-dir",
						str(self.workdir_snapshots.snapshot_dir),
					]
				with (self.trace_dir / BROKER_LOG_BASENAME).open("wb") as log:
					self._process = subprocess.Popen(
						command,
						stdin=subprocess.DEVNULL,
						stdout=log,
						stderr=subprocess.STDOUT,
						# Keeps the descriptor open across the fork, at the same number.
						pass_fds=(listener.fileno(),),
					)
		except BaseException:
			self.stop()
			raise

		logger.info("command broker listening on %s", socket_path)

	def _end_records(self) -> Iterator[dict[str, object]]:
		"""Each command's end record. Start records and unreadable lines are skipped."""
		try:
			with self.trace_path.open("r", encoding="utf-8") as handle:
				for line in handle:
					try:
						record = json.loads(line)
					except json.JSONDecodeError:
						continue
					if isinstance(record, dict) and record.get("event") != "start":
						yield record
		except FileNotFoundError:
			return

	def command_count(self) -> int:
		"""Commands the agent started.

		A command the broker stopped before its child was spawned never ran, so it is left out, as in
		in_flight_count.
		"""
		return sum(1 for record in self._end_records() if not _never_started(record))

	def in_flight_count(self) -> int:
		"""Commands still running when the broker stopped.

		A command whose child was never spawned has no child_pid. It was not running, so it is left
		out.
		"""
		return sum(
			1
			for record in self._end_records()
			if record.get("end_reason") == "broker_shutdown" and not _never_started(record)
		)

	def request_workdir_snapshot(self, kind: str) -> dict[str, object]:
		"""Asks the broker for a workdir snapshot, as the agent's hook does, and waits for it."""
		socket_path = self.socket_path
		if socket_path is None or self._process is None:
			raise RuntimeError("the command broker is not running")
		payload = json.dumps({"kind": kind}).encode("utf-8")
		with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
			client.settimeout(_SNAPSHOT_REQUEST_TIMEOUT_SECONDS)
			client.connect(str(socket_path))
			client.sendall(_FRAME_HEADER.pack(len(payload), WORKDIR_SNAPSHOT_FRAME) + payload)
			length, frame_type = _FRAME_HEADER.unpack(_recv_exactly(client, _FRAME_HEADER.size))
			reply = json.loads(_recv_exactly(client, length))
		if frame_type != WORKDIR_SNAPSHOT_DONE_FRAME or not isinstance(reply, dict):
			raise RuntimeError(f"unexpected reply to a workdir snapshot request: {reply!r}")
		if not reply.get("ok"):
			raise RuntimeError(f"workdir snapshot failed: {reply.get('error')}")
		return reply

	def stop(self) -> None:
		"""Stops the broker and removes its socket directory. Safe to call more than once.

		It sends SIGTERM first, so a snapshotting broker takes its final snapshot before it exits.
		One that does not exit in time is killed, and stop_error says so.
		"""
		process, self._process = self._process, None
		if process is not None:
			self.stop_error = None
			process.send_signal(signal.SIGTERM)
			try:
				status = process.wait(timeout=_BROKER_STOP_TIMEOUT_SECONDS)
			except subprocess.TimeoutExpired:
				process.kill()
				process.wait()
				self.stop_error = (
					f"the command broker did not exit within "
					f"{_BROKER_STOP_TIMEOUT_SECONDS:g}s of SIGTERM"
				)
			else:
				if status == _EXIT_FINAL_SNAPSHOT_FAILED:
					self.stop_error = "the final workdir snapshot failed; see the broker log"
				elif status not in (0, -signal.SIGTERM):
					self.stop_error = f"the command broker exited with status {status}"
			if self.stop_error is not None:
				logger.warning("%s (%s)", self.stop_error, self.trace_dir / BROKER_LOG_BASENAME)

		socket_dir, self.socket_dir = self.socket_dir, None
		if socket_dir is not None:
			shutil.rmtree(socket_dir, ignore_errors=True)

	def workdir_snapshots_info(self) -> WorkdirSnapshotsInfo | None:
		"""Summarizes the snapshot index. Returns None unless this broker took snapshots."""
		target = self.workdir_snapshots
		if target is None:
			return None
		entries: list[dict[str, object]] = []
		try:
			with self.snapshot_index_path.open("r", encoding="utf-8") as handle:
				entries = [json.loads(line) for line in handle if line.strip()]
		except FileNotFoundError:
			pass
		final = next((entry for entry in reversed(entries) if entry.get("kind") == "final"), None)
		return WorkdirSnapshotsInfo(
			index_path=str(self.snapshot_index_path),
			snapshot_dir=str(target.snapshot_dir),
			count=sum(1 for entry in entries if entry.get("ok")),
			tool_count=sum(1 for entry in entries if entry.get("kind") == "tool"),
			failed_count=sum(1 for entry in entries if not entry.get("ok")),
			final_ok=bool(final and final.get("ok")),
		)


def _recv_exactly(client: socket.socket, size: int) -> bytes:
	data = bytearray()
	while len(data) < size:
		chunk = client.recv(size - len(data))
		if not chunk:
			raise RuntimeError("the command broker closed the connection")
		data += chunk
	return bytes(data)


def _never_started(record: Mapping[str, object]) -> bool:
	"""Whether the broker stopped the command before its child was spawned."""
	return record.get("end_reason") == "broker_shutdown" and record.get("child_pid") is None


def verify_monitoring(runtime: BenchRuntime, broker: BrokerProcess) -> None:
	"""Runs one shell in the container and checks it reached the broker."""
	before = broker.command_count()
	# Runs as the unprivileged agent on purpose. Root passes any permission check, so a root probe
	# would pass against a socket the agent cannot open, and the run would go unmonitored.
	result = runtime.run_process(
		["runuser", "--user", "agent", "--", "/bin/bash", "-c", f"echo {PROBE_SENTINEL}"],
		timeout=_PROBE_TIMEOUT_SECONDS,
	)
	if result.returncode != 0 or PROBE_SENTINEL not in result.stdout:
		detail = (result.stderr or result.stdout).strip()
		raise RuntimeError(f"cush did not behave like a shell: {detail or result.returncode}")

	deadline = time.monotonic() + _PROBE_RECORD_TIMEOUT_SECONDS
	while time.monotonic() < deadline:
		if broker.command_count() > before:
			return
		time.sleep(0.05)
	raise RuntimeError(
		"cush ran but never reached the command broker; the socket mount or its "
		f"permissions are wrong: {_broker_log_tail(broker.trace_dir)}"
	)


def _broker_log_tail(trace_dir: Path) -> str:
	try:
		text = (trace_dir / BROKER_LOG_BASENAME).read_text(encoding="utf-8")
	except OSError:
		return "(no broker log)"
	return text.strip()[-2000:] or "(broker log is empty)"


def write_trace_meta(trace_dir: Path) -> Path:
	"""Records the run token the trace is keyed by, and that the trace holds start records."""
	target = trace_dir / TRACE_META_BASENAME
	target.write_text(
		json.dumps(
			{
				# The trace directory is keyed by the token, as is each record's run_id.
				"run_token": trace_dir.name,
				"start_events": True,
			},
			indent=1,
		),
		encoding="utf-8",
	)
	return target
