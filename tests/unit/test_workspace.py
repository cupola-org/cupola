"""Where a run's workspace is created on the host.

Docker tasks that run docker themselves mount the workspace at its host path, so the agent sees
these names. They must not name the benchmark or the task. The workspace is named as a clone of the
upstream repository would be.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from identity_names import identifying_names_in

from config import resolve_settings
from models import (
	ArchiveSource,
	BenchSource,
	GitSource,
	LocalSource,
	OverlaySource,
	RunConfig,
	RuntimeConfig,
	RuntimeMode,
)
from project_config import load_project_config
from runtime import workspace as workspace_module
from runtime.workspace import cleanup_workspace, create_workspace

# Non-empty, so resolve_settings does not read the host's environment.
_NO_OVERRIDES = {"HOME": "/nonexistent"}


def _names_the_benchmark(text: str) -> bool:
	lowered = text.lower()
	return bool(identifying_names_in(lowered)) or "ae_" in lowered


def test_the_default_workspace_root_does_not_name_the_benchmark(tmp_path: Path) -> None:
	settings = resolve_settings(load_project_config(tmp_path), environ=_NO_OVERRIDES)

	assert settings.tmp_workspace_root == Path("/tmp/workspaces")
	assert not _names_the_benchmark(str(settings.tmp_workspace_root))


def test_the_workspace_root_can_still_be_overridden(tmp_path: Path) -> None:
	settings = resolve_settings(
		load_project_config(tmp_path),
		environ={"CUPOLA_EPHEMERAL_WORKSPACE_ROOT": str(tmp_path / "fast-ssd")},
	)

	assert settings.tmp_workspace_root == tmp_path / "fast-ssd"


_UNIZK = "https://github.com/tsinghua-ideal/UniZK.git"
_RUN_DIR = re.compile(r"^[0-9a-f]{8,}$")


def _task(source: BenchSource | None, task_id: str = "asplos25_unizk") -> RunConfig:
	return RunConfig(id=task_id, source=source, runtime=RuntimeConfig(mode=RuntimeMode.DOCKER))


def test_a_workspace_path_names_neither_the_task_nor_the_benchmark(tmp_path: Path) -> None:
	workspace = create_workspace(_task(GitSource(url=_UNIZK), "OSDI24 Kondo"), tmp_path)

	assert workspace.is_dir()
	run_dir = workspace.parent
	assert run_dir.parent == tmp_path
	assert _RUN_DIR.match(run_dir.name)
	relative = str(workspace.relative_to(tmp_path)).lower()
	assert "kondo" not in relative and "osdi24" not in relative
	assert "workspace" not in relative
	assert not _names_the_benchmark(relative)


@pytest.mark.parametrize(
	("url", "name"),
	[
		(_UNIZK, "UniZK"),
		("https://github.com/microsoft/verified-storage", "verified-storage"),
		("https://github.com/bastoica/wasabi.git/", "wasabi"),
		("git@github.com:bastoica/wasabi.git", "wasabi"),
		("https://user:secret-token@example.com/demo.git", "demo"),
		("https://example.com/group/My%20Repo.git", "My-Repo"),
		("/srv/git/kondo/.git", "kondo"),
		# Nothing to name it after.
		("https://example.com/.git", "artifact"),
		# Would be the snapshot directory beside it.
		("https://example.com/group/snapshots.git", "artifact"),
	],
)
def test_a_git_workspace_is_named_after_the_upstream_repository(
	tmp_path: Path, url: str, name: str
) -> None:
	assert create_workspace(_task(GitSource(url=url)), tmp_path).name == name


def test_an_overlaid_git_workspace_is_named_after_the_upstream_repository(
	tmp_path: Path,
) -> None:
	source = OverlaySource(base=GitSource(url=_UNIZK), overlay=LocalSource(path="overlay"))

	assert create_workspace(_task(source), tmp_path).name == "UniZK"


@pytest.mark.parametrize(
	"source",
	[
		LocalSource(path="asplos25_unizk"),
		ArchiveSource(url="https://zenodo.org/records/1/files/UniZK.zip"),
		ArchiveSource(path="asplos25_unizk.tar.gz"),
		None,
	],
)
def test_any_other_workspace_is_named_artifact(tmp_path: Path, source: BenchSource | None) -> None:
	assert create_workspace(_task(source), tmp_path).name == "artifact"


def test_each_run_gets_its_own_private_run_directory(tmp_path: Path) -> None:
	first = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path)
	second = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path)

	assert first != second and first.name == second.name
	assert first.parent.stat().st_mode & 0o777 == 0o700
	assert second.parent.stat().st_mode & 0o777 == 0o700


def test_a_btrfs_workspace_is_a_subvolume_in_the_same_layout(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	created: list[Path] = []
	monkeypatch.setattr(
		workspace_module.btrfs,
		"create_subvolume",
		lambda path: (created.append(path), path.mkdir()),
	)

	workspace = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path, subvolume=True)

	assert created == [workspace]
	assert workspace.name == "UniZK" and _RUN_DIR.match(workspace.parent.name)
	assert workspace.parent.stat().st_mode & 0o777 == 0o700


def test_cleanup_removes_the_run_directory(tmp_path: Path) -> None:
	workspace = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path)
	(workspace.parent / "agent-support").mkdir()
	(workspace / "src").mkdir()

	cleanup_workspace(workspace, keep=False)

	assert not workspace.parent.exists()
	assert tmp_path.is_dir()


def test_cleanup_keeps_the_run_directory_when_asked(tmp_path: Path) -> None:
	workspace = create_workspace(_task(GitSource(url=_UNIZK)), tmp_path)

	cleanup_workspace(workspace, keep=True)

	assert workspace.is_dir()


@pytest.mark.parametrize(
	"run_dir_name", ["kondo", "home", "kondo-notrandom", "kondo-12345678", "1234567", "ABCDEF12"]
)
def test_cleanup_refuses_a_directory_it_did_not_create(tmp_path: Path, run_dir_name: str) -> None:
	workspace = tmp_path / run_dir_name / "UniZK"
	workspace.mkdir(parents=True)

	cleanup_workspace(workspace, keep=False)

	assert workspace.is_dir()
