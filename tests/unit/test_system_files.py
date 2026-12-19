"""Recording the system files the agent's container changed."""

from __future__ import annotations

import json
import subprocess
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


def _fake_docker(
	monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int = 0
) -> list[list[str]]:
	calls: list[list[str]] = []

	def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
		calls.append(cmd)
		return subprocess.CompletedProcess(
			cmd, returncode, stdout=stdout, stderr="no such container"
		)

	monkeypatch.setattr(workspace_capture.subprocess, "run", run)
	return calls


def test_changed_executables_startup_hooks_and_etc_are_recorded(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	calls = _fake_docker(monkeypatch, _DOCKER_DIFF)

	check = check_system_files("abc123", tmp_path)

	assert calls == [["docker", "diff", "abc123"]]
	assert check is not None
	assert check.changed == 12
	assert (check.executables_count, check.python_startup_count, check.etc_count) == (2, 2, 1)
	diff = json.loads((tmp_path / SYSTEM_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	# Directories and the shell monitor's own bash are left out. So is everything else.
	assert diff == {
		"changed": 12,
		"executables": ["C /usr/bin/cat", "A /usr/local/bin/python3"],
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
