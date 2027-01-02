"""Cleanup deletes the run directory create_workspace made, whatever the agent linked."""

import shutil
from pathlib import Path

from models import GitSource
from runtime.workspace import cleanup_workspace, create_workspace

from .test_workspace import _UNIZK, _task


def test_cleanup_removes_its_own_run_directory_when_the_workspace_became_a_symlink(
	tmp_path: Path,
) -> None:
	mine = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path)
	other = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path)
	(other / "results").mkdir()
	# The agent replaces its workspace with a link to another run's workspace.
	shutil.rmtree(mine)
	mine.symlink_to(other)

	cleanup_workspace(mine, keep=False)

	assert not mine.parent.exists()
	assert (other / "results").is_dir()


def test_cleanup_refuses_a_run_directory_that_is_a_symlink(tmp_path: Path) -> None:
	other = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path)
	linked = tmp_path / "abcdef12"
	linked.symlink_to(other.parent)

	cleanup_workspace(linked / other.name, keep=False)

	assert other.is_dir() and linked.is_symlink()
