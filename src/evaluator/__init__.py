"""The evaluator package's public API."""

from __future__ import annotations

from pathlib import Path

from constants import ARTIFACT_DIRNAME, OraclePhaseName
from models import (
	OracleFailureMode,
	OracleInput,
	OraclePhaseResult,
	OracleResult,
	OracleScoreMode,
	OracleStatus,
	TaskManifest,
	UpstreamConfig,
)

from .loader import TaskBundleError, load_task_spec


def artifact_dir_for(task_dir: Path) -> Path:
	return (task_dir.expanduser().resolve() / ARTIFACT_DIRNAME).resolve(strict=False)


def has_local_artifact(task_dir: Path) -> bool:
	artifact_dir = artifact_dir_for(task_dir)
	return artifact_dir.is_dir() and any(
		not entry.name.startswith(".") for entry in artifact_dir.iterdir()
	)


def local_artifact_error(task_dir: Path, upstream: UpstreamConfig) -> str | None:
	"""Returns why a task cannot run from its local artifact, or None if it can."""
	if not upstream.uses_local_artifact or has_local_artifact(task_dir):
		return None
	setting = f'artifact_mode = "{upstream.artifact_mode.value}"'
	return f"{setting} requires a non-empty {ARTIFACT_DIRNAME}/ directory"


__all__ = [
	"TaskBundleError",
	"TaskManifest",
	"OracleFailureMode",
	"OracleInput",
	"OraclePhaseName",
	"OraclePhaseResult",
	"OracleResult",
	"OracleScoreMode",
	"OracleStatus",
	"artifact_dir_for",
	"has_local_artifact",
	"load_task_spec",
	"local_artifact_error",
]
