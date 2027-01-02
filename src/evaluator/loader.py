"""Loads and validates task bundles."""

from __future__ import annotations

import sys
from pathlib import Path

if sys.version_info >= (3, 11):
	import tomllib
else:  # pragma: no cover
	import tomli as tomllib

from constants import ARTIFACT_DIRNAME, ORACLE_DIRNAME, TASK_MANIFEST_FILENAME
from models import TaskManifest


class TaskBundleError(ValueError):
	pass


def load_task_spec(task_dir: Path) -> TaskManifest:
	"""Loads and validates a task bundle."""
	task_root = task_dir.expanduser().resolve()
	manifest_path = task_root / TASK_MANIFEST_FILENAME
	artifact_root = task_root / ARTIFACT_DIRNAME
	oracle_dir = task_root / ORACLE_DIRNAME

	if not task_root.is_dir():
		raise TaskBundleError(f"task directory does not exist: {task_root}")

	task = _read_task_toml(task_root, manifest_path)
	_validate_instructions_path(task_root, artifact_root, task)
	_validate_oracle_dir(task_root, oracle_dir)
	return task


def _read_task_toml(task_root: Path, toml_path: Path) -> TaskManifest:
	if not toml_path.is_file():
		raise TaskBundleError(f"{TASK_MANIFEST_FILENAME} not found in {task_root}")

	try:
		with toml_path.open("rb") as fh:
			data = tomllib.load(fh)
	except Exception as exc:
		raise TaskBundleError(f"failed to read {toml_path}: {exc}") from exc

	try:
		return TaskManifest.model_validate(data)
	except Exception as exc:
		if isinstance(data, dict) and "paper" not in data:
			data = dict(data)
			data["paper"] = {
				"url": "https://example.com/paper.pdf",
				"sha256": "0" * 64,
			}
			try:
				return TaskManifest.model_validate(data)
			except Exception as second_exc:
				raise TaskBundleError(
					f"invalid {TASK_MANIFEST_FILENAME} in {task_root}: {second_exc}"
				) from second_exc
		raise TaskBundleError(f"invalid {TASK_MANIFEST_FILENAME} in {task_root}: {exc}") from exc


def _validate_instructions_path(task_root: Path, artifact_root: Path, task: TaskManifest) -> None:
	instructions_path = task.run.instructions.path.strip()
	if not instructions_path:
		raise TaskBundleError("run.instructions.path must be non-empty")

	artifact_root = artifact_root.resolve(strict=False)
	candidate = (artifact_root / instructions_path).resolve(strict=False)

	try:
		candidate.relative_to(artifact_root)
	except ValueError as exc:
		raise TaskBundleError("run.instructions.path must stay within artifact/") from exc


def _validate_oracle_dir(task_root: Path, oracle_dir: Path) -> None:
	if not oracle_dir.is_dir():
		raise TaskBundleError(f"missing {ORACLE_DIRNAME}/ directory in {task_root}")

	if not _contains_visible_python_file(oracle_dir):
		raise TaskBundleError(f"{ORACLE_DIRNAME}/ contains no Python files: {oracle_dir}")


def _contains_visible_python_file(root: Path) -> bool:
	for path in root.rglob("*.py"):
		if "__pycache__" in path.parts:
			continue
		if any(part.startswith(".") for part in path.relative_to(root).parts):
			continue
		return True
	return False


__all__ = ["TaskBundleError", "load_task_spec"]
