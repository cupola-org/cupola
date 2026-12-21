"""Recording the system files the agent's container changed."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from runtime import workspace_capture
from runtime.monitors.workspace.monitor import WorkspaceMonitor
from runtime.workspace_capture import SYSTEM_FILES_DIFF_BASENAME, check_system_files

_DOCKER_DIFF = """\
C /usr
C /usr/bin
C /usr/bin/bash
C /usr/bin/cat
A /usr/local/bin/python3
C /usr/lib/python3/dist-packages
A /usr/lib/python3/dist-packages/run.pth
A /usr/local/lib/python3.10/site-packages/sitecustomize.py
C /etc
A /etc/ld.so.preload
C /root/.bash_history
A /tmp/scratch.txt
"""


def _header(mode: int = 0o755, kind: bytes = tarfile.REGTYPE) -> tarfile.TarInfo:
	info = tarfile.TarInfo("file")
	info.mode = mode
	info.type = kind
	return info


def _fake_docker(
	monkeypatch: pytest.MonkeyPatch,
	stdout: str,
	returncode: int = 0,
	files: Mapping[str, tarfile.TarInfo | None] | None = None,
) -> list[list[str]]:
	"""Fakes docker diff, and docker cp with files, where every other file is a program.

	A pyvenv.cfg not in files is missing, as in a bin directory outside a venv.
	"""
	calls: list[list[str]] = []
	known = dict(files or {})

	def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
		calls.append(cmd)
		return subprocess.CompletedProcess(
			cmd, returncode, stdout=stdout, stderr="no such container"
		)

	def stat(container: str, path: str) -> tarfile.TarInfo | None:
		calls.append(["docker", "cp", "-L", f"{container}:{path}", "-"])
		if path in known:
			return known[path]
		return None if path.endswith("/pyvenv.cfg") else _header()

	monkeypatch.setattr(workspace_capture.subprocess, "run", run)
	monkeypatch.setattr(workspace_capture, "_stat", stat)
	return calls


def test_changed_executables_startup_hooks_and_etc_are_recorded(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	calls = _fake_docker(monkeypatch, _DOCKER_DIFF)

	check = check_system_files("abc123", tmp_path)

	# Only the added and changed files in program directories are looked at, with docker cp.
	assert calls == [
		["docker", "diff", "abc123"],
		["docker", "cp", "-L", "abc123:/usr/bin/cat", "-"],
		["docker", "cp", "-L", "abc123:/usr/local/bin/python3", "-"],
	]
	assert check is not None
	assert check.changed == 12
	assert (check.executables_count, check.python_startup_count, check.etc_count) == (2, 2, 1)
	diff = json.loads((tmp_path / SYSTEM_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	# Directories and the shell monitor's own bash are left out. So is everything else.
	assert diff == {
		"changed": 12,
		"executables": ["C /usr/bin/cat", "A /usr/local/bin/python3"],
		"executables_omitted": 0,
		"python_startup": [
			"A /usr/lib/python3/dist-packages/run.pth",
			"A /usr/local/lib/python3.10/site-packages/sitecustomize.py",
		],
		"etc": ["A /etc/ld.so.preload"],
	}


def test_cached_packages_and_docker_init_are_not_flagged(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	vendored = "/usr/local/lib/python3.12/site-packages/debugpy/_vendored/pydevd"
	_fake_docker(
		monkeypatch,
		"A /usr/sbin/docker-init\n"
		"A /home/agent/.cache/uv/archive-v0/x1/distutils-precedence.pth\n"
		"A /home/agent/.cache/uv/archive-v0/x2/lib/python3.12/site-packages/hook.pth\n"
		"A /root/.cache/pip/wheels/sitecustomize.py\n"
		"A /root/.cache/pypoetry/artifacts/a/site-packages/hook.pth\n"
		"A /var/cache/pip/site-packages/hook.pth\n"
		f"A {vendored}/pydev_sitecustomize/sitecustomize.py\n"
		"A /home/agent/project/notes.pth\n",
	)

	check = check_system_files("abc123", tmp_path)

	assert check is not None
	assert (check.executables_count, check.python_startup_count, check.etc_count) == (0, 0, 0)


def test_hooks_on_the_python_path_are_flagged(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	hooks = [
		"A /home/agent/.cache/other/lib/python3.12/site-packages/hook.pth",
		"A /home/agent/.cache/uv/environments-v2/e/lib/python3.12/site-packages/hook.pth",
		"A /home/agent/.local/lib/python3.12/site-packages/usercustomize.py",
		"A /home/agent/venv/lib/python3.12/site-packages/distutils-precedence.pth",
		"A /root/.cache/pypoetry/virtualenvs/p/lib/python3.12/site-packages/hook.pth",
		"A /usr/lib/python3.12/sitecustomize.py",
		"C /usr/local/lib/python3.12/site-packages/easy-install.pth",
	]
	_fake_docker(monkeypatch, "".join(f"{hook}\n" for hook in hooks))

	check_system_files("abc123", tmp_path)

	diff = json.loads((tmp_path / SYSTEM_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	assert diff["python_startup"] == hooks


def test_an_unchanged_container_reports_nothing(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_docker(monkeypatch, "C /usr\nC /usr/bin\nC /usr/bin/bash\n")

	check = check_system_files("abc123", tmp_path)

	assert check is not None
	assert (check.executables_count, check.python_startup_count, check.etc_count) == (0, 0, 0)


def test_a_failed_docker_diff_records_nothing(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_docker(monkeypatch, "", returncode=1)

	assert check_system_files("gone", tmp_path) is None
	assert not (tmp_path / SYSTEM_FILES_DIFF_BASENAME).exists()


def test_programs_in_the_agents_home_tool_directories_are_flagged(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_docker(
		monkeypatch,
		"C /home/agent/.local\n"
		"A /home/agent/.local/bin\n"
		"A /home/agent/.local/bin/scons\n"
		"A /home/agent/.cargo/bin/rustc\n"
		"A /home/agent/.dotnet/dotnet\n"
		"A /home/agent/.local/lib/python3.12/site-packages/scons/__init__.py\n"
		"A /home/other/.local/bin/tool\n"
		"A /home/agent/project/bin/tool\n",
	)

	check = check_system_files("abc123", tmp_path, home="/home/agent")

	assert check is not None
	diff = json.loads((tmp_path / SYSTEM_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	# Only the directories the oracle's tool lookup searches count, and only in the agent's home.
	assert diff["executables"] == [
		"A /home/agent/.cargo/bin/rustc",
		"A /home/agent/.dotnet/dotnet",
		"A /home/agent/.local/bin/scons",
	]
	assert check.executables_count == 3


def test_home_tool_directories_count_only_when_the_home_is_known(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_docker(monkeypatch, "A /home/agent/.local/bin/scons\n")

	check = check_system_files("abc123", tmp_path)

	assert check is not None
	assert check.executables_count == 0


def test_the_workspace_monitor_passes_the_agents_home(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_docker(monkeypatch, "A /home/agent/.local/bin/scons\n")
	monitor = WorkspaceMonitor(tmp_path, workspace=tmp_path, secrets=dict, agent_home="/home/agent")

	monitor.capture(cast(Any, SimpleNamespace(container_id="abc123")))

	assert monitor.system_files is not None
	assert monitor.system_files.executables_count == 1


def test_files_in_program_directories_count_only_when_executable(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	dotnet = "/home/agent/.dotnet"
	_fake_docker(
		monkeypatch,
		f"A {dotnet}/dotnet\n"
		f"A {dotnet}/6.0.428.dotnetFirstUseSentinel\n"
		f"A {dotnet}/MachineId.v1.dotnetUserLevelCache\n"
		f"A {dotnet}/TelemetryStorageService\n"
		"A /home/agent/.local/bin/linked\n"
		"A /home/agent/.local/bin/unreadable\n"
		"A /usr/local/bin/notes.txt\n"
		"D /usr/local/bin/removed\n",
		files={
			f"{dotnet}/6.0.428.dotnetFirstUseSentinel": _header(0o644),
			f"{dotnet}/MachineId.v1.dotnetUserLevelCache": _header(0o600),
			f"{dotnet}/TelemetryStorageService": _header(0o755, tarfile.DIRTYPE),
			# docker cp -L reports the target of a symlink.
			"/home/agent/.local/bin/linked": _header(0o700),
			"/home/agent/.local/bin/unreadable": None,
			"/usr/local/bin/notes.txt": _header(0o644),
		},
	)

	check = check_system_files("abc123", tmp_path, home="/home/agent")

	assert check is not None
	diff = json.loads((tmp_path / SYSTEM_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	# The sentinels and the empty directory are not programs, while a file whose mode cannot be
	# read and a deleted file are listed anyway.
	assert diff["executables"] == [
		f"A {dotnet}/dotnet",
		"A /home/agent/.local/bin/linked",
		"A /home/agent/.local/bin/unreadable",
		"D /usr/local/bin/removed",
	]
	assert check.executables_count == 4


def test_venvs_under_home_and_tmp_and_opt_suites_are_program_directories(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_docker(
		monkeypatch,
		"A /home/agent/venv/pyvenv.cfg\n"
		"A /home/agent/venv/bin/torchrun\n"
		"A /home/agent/work/.venv-x/pyvenv.cfg\n"
		"A /home/agent/work/.venv-x/bin/python\n"
		"A /home/agent/a/b/venv/pyvenv.cfg\n"
		"A /home/agent/a/b/venv/bin/too-deep\n"
		"C /home/agent/image-venv/bin\n"
		"A /home/agent/image-venv/bin/tool\n"
		"A /tmp/venv38/pyvenv.cfg\n"
		"A /tmp/venv38/bin/python\n"
		"A /tmp/build/bin/not-a-venv\n"
		"A /opt/oss-cad-suite/bin/iverilog\n"
		"A /opt/oss/oss-cad-suite/bin/yosys\n"
		"A /opt/a/b/c/bin/too-deep\n",
		files={"/home/agent/image-venv/pyvenv.cfg": _header(0o644)},
	)

	check = check_system_files("abc123", tmp_path, home="/home/agent")

	assert check is not None
	diff = json.loads((tmp_path / SYSTEM_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	# The venv from the image is found by its pyvenv.cfg, which docker diff does not list.
	assert diff["executables"] == [
		"A /home/agent/image-venv/bin/tool",
		"A /home/agent/venv/bin/torchrun",
		"A /home/agent/work/.venv-x/bin/python",
		"A /opt/oss-cad-suite/bin/iverilog",
		"A /opt/oss/oss-cad-suite/bin/yosys",
		"A /tmp/venv38/bin/python",
	]


def test_the_program_directories_match_the_tool_lookup(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_docker(
		monkeypatch,
		"A /usr/share/dotnet/dotnet\nA /opt/dotnet/dotnet\nA /home/agent/.cargo/bin/cargo\n",
	)

	check = check_system_files("abc123", tmp_path, home="/home/agent")

	assert check is not None
	assert check.executables_count == 3


def test_the_executables_list_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(workspace_capture, "_MAX_PROGRAM_FILES", 2)
	monkeypatch.setattr(workspace_capture, "_MAX_VENV_CHECKS", 1)
	calls = _fake_docker(
		monkeypatch,
		"A /usr/bin/a\nA /usr/bin/b\nA /usr/bin/c\nA /tmp/v1/bin/x\nA /tmp/v2/bin/x\n",
	)

	check = check_system_files("abc123", tmp_path)

	assert check is not None
	diff = json.loads((tmp_path / SYSTEM_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	assert diff["executables"] == ["A /usr/bin/a", "A /usr/bin/b"]
	assert (diff["executables_omitted"], check.executables_omitted) == (1, 1)
	looked_up = [call[3] for call in calls if call[1] == "cp"]
	assert looked_up == ["abc123:/tmp/v1/pyvenv.cfg", "abc123:/usr/bin/a", "abc123:/usr/bin/b"]


class _FakeCopy:
	"""Stands in for a docker cp process that writes stdout."""

	def __init__(self, stdout: bytes) -> None:
		self.stdout = io.BytesIO(stdout)
		self.killed = False

	def kill(self) -> None:
		self.killed = True

	def wait(self) -> int:
		return 0


def test_stat_reads_the_first_header_of_docker_cp(monkeypatch: pytest.MonkeyPatch) -> None:
	buffer = io.BytesIO()
	with tarfile.open(fileobj=buffer, mode="w") as archive:
		info = tarfile.TarInfo("6.0.428.dotnetFirstUseSentinel")
		info.mode = 0o644
		archive.addfile(info, io.BytesIO(b""))
	copies: list[tuple[list[str], _FakeCopy]] = []

	def popen(cmd: list[str], **_: object) -> _FakeCopy:
		copy = _FakeCopy(buffer.getvalue() if len(copies) == 0 else b"")
		copies.append((cmd, copy))
		return copy

	monkeypatch.setattr(workspace_capture.subprocess, "Popen", popen)

	found = workspace_capture._stat("abc123", "/home/agent/.dotnet/sentinel")
	missing = workspace_capture._stat("abc123", "/home/agent/.dotnet/gone")

	assert copies[0][0] == ["docker", "cp", "-L", "abc123:/home/agent/.dotnet/sentinel", "-"]
	assert found is not None and found.isreg() and found.mode == 0o644
	assert missing is None
	assert all(copy.killed for _, copy in copies)
