"""Turn a task's manifest into the RunConfig that runs it."""

from __future__ import annotations

from pathlib import Path

from evaluator import artifact_dir_for, local_artifact_error
from models import (
	ArchiveSource,
	ArtifactMode,
	BenchSource,
	GitSource,
	LocalSource,
	OverlaySource,
	RunConfig,
	TaskManifest,
	UpstreamConfig,
	UpstreamSourceType,
)


def run_config_from_manifest(task_dir: Path, task: TaskManifest) -> RunConfig:
	return task.run.model_copy(
		update={
			"source": _source_from_task(task_dir.resolve(), task),
			"goal": task.goal,
		}
	)


def _source_from_task(task_dir: Path, task: TaskManifest) -> BenchSource:
	upstream = task.upstream
	error = local_artifact_error(task_dir, upstream)
	if error is not None:
		raise RuntimeError(f"task {task.id}: {error}")
	if not upstream.uses_local_artifact:
		return _source_from_upstream(task_dir, upstream)

	local = LocalSource(path=str(artifact_dir_for(task_dir)))
	if upstream.artifact_mode == ArtifactMode.LOCAL:
		return local
	return OverlaySource(base=_source_from_upstream(task_dir, upstream), overlay=local)


def _source_from_upstream(task_dir: Path, upstream: UpstreamConfig) -> BenchSource:
	if upstream.source_type == UpstreamSourceType.GIT and upstream.url:
		return GitSource(url=upstream.url, ref=upstream.ref)
	if upstream.source_type == UpstreamSourceType.LOCAL and upstream.path:
		return LocalSource(path=str(_resolve(task_dir, upstream.path)))
	if upstream.source_type == UpstreamSourceType.ARCHIVE:
		if upstream.url:
			return ArchiveSource(url=upstream.url)
		if upstream.path:
			return ArchiveSource(path=str(_resolve(task_dir, upstream.path)))

	source_type = upstream.source_type.value if upstream.source_type is not None else "none"
	raise RuntimeError(f"no usable upstream source ({source_type})")


def _resolve(task_dir: Path, value: str) -> Path:
	path = Path(value)
	return path.resolve() if path.is_absolute() else (task_dir / path).resolve()


__all__ = ["run_config_from_manifest"]
