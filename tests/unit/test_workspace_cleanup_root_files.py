"""Cleaning a workspace that an artifact's own containers left files owned by root in."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from models import GitSource, RunConfig, RuntimeConfig
from runtime.workspace import cleanup_workspace, create_workspace

_IMAGE = "agent-env:latest"


def _workspace(tmp_path: Path) -> Path:
	run_config = RunConfig(
		id="koala",
		source=GitSource(url="https://github.com/example/koala.git"),
		runtime=RuntimeConfig(mode="docker"),
	)
	workspace = create_workspace(run_config, tmp_path)
	(workspace / "bio" / "inputs").mkdir(parents=True)
	return workspace


def _root_owned_files(monkeypatch: pytest.MonkeyPatch, *, deleted_by: set[str]) -> list[list[str]]:
	"""Makes rmtree fail until a fake command in deleted_by has run, and records the commands."""
	real_rmtree = shutil.rmtree
	root_files = [True]
	commands: list[list[str]] = []

	def rmtree(path: Path, ignore_errors: bool = False, **kwargs: Any) -> None:
		if not root_files[0]:
			real_rmtree(path, ignore_errors=ignore_errors)
		elif not ignore_errors:
			raise PermissionError(13, "Permission denied", str(Path(path) / "bio" / "inputs"))

	def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
		commands.append(command)
		if command[0] in deleted_by:
			root_files[0] = False
			return subprocess.CompletedProcess(command, 0, "", "")
		return subprocess.CompletedProcess(command, 1, "", "denied")

	monkeypatch.setattr(shutil, "rmtree", rmtree)
	monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
	monkeypatch.setattr(subprocess, "run", run)
	return commands


def test_a_container_deletes_only_the_run_directory(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	workspace = _workspace(tmp_path)
	commands = _root_owned_files(monkeypatch, deleted_by={"docker"})

	cleanup_workspace(workspace, keep=False, image=_IMAGE)

	assert not workspace.parent.exists()
	assert tmp_path.is_dir()
	assert commands == [
		[
			*("docker", "run", "--rm", "--pull", "never", "--user", "0:0"),
			*("--entrypoint", "find", "-v", f"{workspace.parent}:/w", _IMAGE),
			*("/w", "-mindepth", "1", "-delete"),
		]
	]


def test_sudo_deletes_the_run_directory_when_the_container_fails(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	workspace = _workspace(tmp_path)
	commands = _root_owned_files(monkeypatch, deleted_by={"sudo"})

	cleanup_workspace(workspace, keep=False, image=_IMAGE)

	assert not workspace.parent.exists()
	assert [command[0] for command in commands] == ["docker", "sudo"]
	assert commands[1] == ["sudo", "-n", "rm", "-rf", "--", str(workspace.parent)]


def test_without_an_image_only_sudo_is_tried(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	workspace = _workspace(tmp_path)
	commands = _root_owned_files(monkeypatch, deleted_by={"sudo"})

	cleanup_workspace(workspace, keep=False)

	assert not workspace.parent.exists()
	assert [command[0] for command in commands] == ["sudo"]


def test_a_failed_cleanup_warns_once_without_a_traceback(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
	workspace = _workspace(tmp_path)
	_root_owned_files(monkeypatch, deleted_by=set())

	with caplog.at_level(logging.INFO, logger="runtime.workspace"):
		cleanup_workspace(workspace, keep=False, image=_IMAGE)

	assert workspace.is_dir()
	records = [record for record in caplog.records if record.levelno >= logging.WARNING]
	assert len(records) == 1
	assert str(workspace.parent) in records[0].getMessage()
	assert records[0].exc_info is None
