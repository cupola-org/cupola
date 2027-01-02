from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from evaluator.authoring.task_spec import write_task_spec
from evaluator.authoring.validate import validate_task_bundle
from evaluator.loader import load_task_spec
from models import ArtifactMode, LocalSource, OverlaySource, UpstreamConfig, UpstreamSourceType
from runtime.tasks import run_config_from_manifest

_FIXTURE = (
	Path(__file__).parents[1]
	/ "integration"
	/ "mock-task"
	/ "fixture"
	/ "bundles"
	/ "mock_apt_task"
)


def _copy_task(tmp_path: Path) -> Path:
	task_dir = tmp_path / "mock_apt_task"
	shutil.copytree(_FIXTURE, task_dir)
	return task_dir


def test_local_artifact_mode_uses_task_artifact(tmp_path: Path) -> None:
	task_dir = _copy_task(tmp_path)
	task = load_task_spec(task_dir)
	task.upstream = task.upstream.model_copy(
		update={
			"artifact_mode": ArtifactMode.LOCAL,
			"source_type": None,
			"path": None,
		}
	)

	source = run_config_from_manifest(task_dir, task).source

	assert isinstance(source, LocalSource)
	assert Path(source.path) == task_dir / "artifact"


def test_upstream_artifact_mode_uses_configured_source(tmp_path: Path) -> None:
	task_dir = _copy_task(tmp_path)
	upstream_dir = task_dir / "upstream"
	upstream_dir.mkdir()
	task = load_task_spec(task_dir)
	task.upstream = task.upstream.model_copy(
		update={
			"artifact_mode": ArtifactMode.UPSTREAM,
			"source_type": UpstreamSourceType.LOCAL,
			"path": "upstream",
		}
	)

	source = run_config_from_manifest(task_dir, task).source

	assert isinstance(source, LocalSource)
	assert Path(source.path) == upstream_dir


def test_overlay_artifact_mode_combines_upstream_and_local_copy(tmp_path: Path) -> None:
	task_dir = _copy_task(tmp_path)
	upstream_dir = task_dir / "upstream"
	upstream_dir.mkdir()
	task = load_task_spec(task_dir)
	task.upstream = task.upstream.model_copy(
		update={
			"artifact_mode": ArtifactMode.OVERLAY,
			"source_type": UpstreamSourceType.LOCAL,
			"path": "upstream",
		}
	)

	source = run_config_from_manifest(task_dir, task).source

	assert isinstance(source, OverlaySource)
	assert isinstance(source.base, LocalSource)
	assert Path(source.base.path) == upstream_dir
	assert Path(source.overlay.path) == task_dir / "artifact"


@pytest.mark.parametrize("artifact", ["missing", "empty", "present"])
@pytest.mark.parametrize(
	"mode", [None, ArtifactMode.UPSTREAM, ArtifactMode.LOCAL, ArtifactMode.OVERLAY]
)
def test_validate_and_runtime_agree_on_local_artifact(
	tmp_path: Path, mode: ArtifactMode | None, artifact: str
) -> None:
	task_dir = _copy_task(tmp_path)
	(task_dir / "upstream").mkdir()
	manifest = task_dir / "task.toml"
	text = manifest.read_text(encoding="utf-8")
	upstream = ['source_type = "local"', 'path = "upstream"']
	if mode is not None:
		upstream.append(f'artifact_mode = "{mode.value}"')
	# The fixture's [upstream] table is last, so the test replaces the whole table.
	text = text[: text.index("[upstream]")] + "\n".join(["[upstream]", *upstream]) + "\n"
	manifest.write_text(text, encoding="utf-8")
	artifact_dir = task_dir / "artifact"
	shutil.rmtree(artifact_dir)
	if artifact != "missing":
		artifact_dir.mkdir()
	if artifact == "present":
		(artifact_dir / "README.md").write_text("x\n", encoding="utf-8")

	issues = {issue.code for issue in validate_task_bundle(task_dir).issues}
	try:
		run_config_from_manifest(task_dir, load_task_spec(task_dir))
	except RuntimeError:
		runtime_ok = False
	else:
		runtime_ok = True
	assert issues <= {"missing_artifact_dir"}
	assert ("missing_artifact_dir" not in issues) == runtime_ok


def test_unset_artifact_mode_is_upstream(tmp_path: Path) -> None:
	assert UpstreamConfig().artifact_mode == ArtifactMode.UPSTREAM
	assert not UpstreamConfig().uses_local_artifact
	task_dir = _copy_task(tmp_path)
	task = load_task_spec(task_dir)
	write_task_spec(task, task_dir)
	assert 'artifact_mode = "upstream"' in (task_dir / "task.toml").read_text(encoding="utf-8")
