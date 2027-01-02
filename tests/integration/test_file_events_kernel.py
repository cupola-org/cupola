"""The eBPF recorder against a real container, and what each --file-events mode keeps.

Needs Docker, privileged containers, and the recorder image already built. The first monitored run
builds it.
"""

from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from runtime.monitors.ebpf.recorder import MAP_CAP, FileEventsRecorder, image_tag

_TARGET_IMAGE = "ubuntu:26.04"
_LIBRARY_READS = ("/usr/lib/", "/usr/lib64/", "/lib/", "/lib64/", "/usr/share/locale/")
# Each cat is a new process that opens the same file. Then come a pseudo-file read, a write to
# /dev/shm, and repeated opens before and after a rename.
_WORKLOAD = (
	"for i in $(seq 50); do cat /etc/hostname >/dev/null; done; "
	"head -c1 /proc/self/status >/dev/null; echo x > /dev/shm/probe; "
	"exec 3>/tmp/probe; echo y >&3; exec 4>/tmp/probe; echo z >&4; "
	"exec 5</tmp/probe; exec 6</tmp/probe; "
	"mv /tmp/probe /tmp/probe-renamed; exec 7>>/tmp/probe-renamed"
)


def _available(*args: str) -> bool:
	return subprocess.run(["docker", *args], capture_output=True, check=False).returncode == 0


@pytest.fixture(scope="module", autouse=True)
def _require_docker_and_images() -> None:
	if shutil.which("docker") is None or not _available("info"):
		pytest.skip("docker is unavailable")
	for image in (image_tag(), _TARGET_IMAGE):
		if not _available("image", "inspect", image):
			pytest.skip(f"image {image} is not built or pulled")


def _record(tmp_path: Path, mode: str, **options: int) -> list[list[str]]:
	name = f"file-events-test-{uuid.uuid4().hex[:8]}"
	subprocess.run(
		["docker", "run", "-d", "--name", name, _TARGET_IMAGE, "sleep", "300"], check=True
	)
	raw = tmp_path / f"{mode}.tsv"
	recorder = FileEventsRecorder(raw, build_log=tmp_path / "build.log", mode=mode, **options)
	try:
		recorder.start(name)
		subprocess.run(["docker", "exec", name, "bash", "-c", _WORKLOAD], check=True)
	finally:
		recorder.stop()
		subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
	return [line.split("\t") for line in raw.read_text(encoding="utf-8").splitlines()]


def _opens(rows: list[list[str]]) -> list[list[str]]:
	return [row for row in rows if row[0] in ("open_read", "open_write") and len(row) == 6]


def test_filtered_drops_host_helpers_pseudo_files_and_library_reads(tmp_path: Path) -> None:
	rows = _record(tmp_path, "filtered")
	opens = _opens(rows)

	assert not [r for r in opens + [r for r in rows if r[0] == "open_exec"] if r[3] == "0"]
	assert not [r for r in opens if r[5].startswith(("/proc/", "/sys/"))]
	assert {r[5] for r in opens if r[5].startswith("/dev/")} <= {"/dev/shm/probe"}
	assert [r for r in opens if r[0] == "open_write" and r[5] == "/dev/shm/probe"]
	assert not [r for r in opens if r[0] == "open_read" and r[5].startswith(_LIBRARY_READS)]
	assert not [r for r in opens if r[0] == "open_read" and r[5] == "/etc/ld.so.cache"]
	assert len([r for r in opens if r[5] == "/etc/hostname"]) == 50
	assert len([r for r in rows if r[0] == "fork"]) >= 50
	# A host-side helper with container pid 0 forking another is not the container's.
	assert not [r for r in rows if r[0] == "fork" and r[6] == "0"]
	assert rows[0][0] == "clock" and rows[1] == ["mode", "filtered", str(MAP_CAP)]
	assert rows[-1] == ["lost", "0"]
	# Keep both write opens at the old path and the reopen at the new path.
	assert [r[5] for r in opens if r[0] == "open_write" and r[5].startswith("/tmp/probe")] == [
		"/tmp/probe",
		"/tmp/probe",
		"/tmp/probe-renamed",
	]
	(first,) = [r for r in opens if r[0] == "open_read" and r[5] == "/tmp/probe"]
	assert [r for r in rows if r[0] == "repeat" and r[1:4] == [first[1], first[3], first[4]]]
	(repeat,) = [r for r in rows if r[0] == "repeat" and r[1] == first[1]]
	assert repeat[4] == "1" and int(repeat[5]) > int(first[1])
	assert not [r for r in rows if r[0] in ("capped",) or r[0].startswith("@")]


def test_all_keeps_pseudo_files_and_library_reads(tmp_path: Path) -> None:
	rows = _record(tmp_path, "all")
	opens = _opens(rows)

	assert [r for r in opens if r[5].startswith("/proc/")]
	assert [r for r in opens if r[0] == "open_read" and r[5].startswith(_LIBRARY_READS)]
	assert len([r for r in opens if r[5] == "/etc/hostname"]) == 50
	# Two redirections, two opens. The open overlayfs makes of the file beneath does not count.
	assert len([r for r in opens if r[0] == "open_write" and r[5] == "/tmp/probe"]) == 2
	assert [r for r in rows if r[0] == "fork" and r[6] == "0"]


def test_repeats_print_again_once_the_seen_map_is_full(tmp_path: Path) -> None:
	rows = _record(tmp_path, "filtered", map_cap=1)

	assert len([r for r in _opens(rows) if r[0] == "open_read" and r[5] == "/tmp/probe"]) == 2
	assert ["capped", "1"] in rows
