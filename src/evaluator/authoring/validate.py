"""Validates the structure of a Cupola task bundle."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from constants import ORACLE_DIRNAME, REFS_DIRNAME, TASK_MANIFEST_FILENAME
from evaluator import artifact_dir_for, local_artifact_error
from evaluator.loader import TaskBundleError, load_task_spec
from evaluator.oracles.discovery import OracleLoadError, discover_oracle_classes


@dataclass(frozen=True, slots=True)
class ValidationIssue:
	code: str
	path: str
	message: str
	severity: str = "error"


@dataclass(frozen=True, slots=True)
class ValidationResult:
	issues: tuple[ValidationIssue, ...]

	@property
	def ok(self) -> bool:
		return not any(issue.severity == "error" for issue in self.issues)


def validate_task_bundle(task_dir: Path) -> ValidationResult:
	"""Checks a task directory and returns every problem it finds.

	The task needs task.toml, refs/ and oracles/. task.toml must load, a task that runs from its
	local artifact needs a non-empty artifact/ directory, and the oracle classes must load. Each
	check runs after a failed one, so the result lists all the problems.
	"""
	root = task_dir.resolve()
	manifest_path = root / TASK_MANIFEST_FILENAME
	refs_dir = root / REFS_DIRNAME
	oracle_dir = root / ORACLE_DIRNAME
	issues: list[ValidationIssue] = []

	_require_file(manifest_path, "missing_task_toml", issues)
	_require_dir(refs_dir, "missing_refs_dir", issues)
	_require_dir(oracle_dir, "missing_oracles_dir", issues)

	if manifest_path.is_file():
		try:
			task = load_task_spec(root)
		except TaskBundleError as exc:
			issues.append(
				ValidationIssue(
					code="invalid_task_spec",
					path=str(manifest_path),
					message=str(exc),
				)
			)
		else:
			error = local_artifact_error(root, task.upstream)
			if error is not None:
				issues.append(
					ValidationIssue(
						code="missing_artifact_dir",
						path=str(artifact_dir_for(root)),
						message=error,
					)
				)

	if oracle_dir.is_dir():
		try:
			discover_oracle_classes(root)
		except OracleLoadError as exc:
			issues.append(
				ValidationIssue(
					code="invalid_oracles",
					path=str(oracle_dir),
					message=str(exc),
				)
			)

	return ValidationResult(issues=tuple(issues))


def _require_file(path: Path, code: str, issues: list[ValidationIssue]) -> None:
	if not path.is_file():
		issues.append(
			ValidationIssue(code=code, path=str(path), message="required file is missing")
		)


def _require_dir(path: Path, code: str, issues: list[ValidationIssue]) -> None:
	if not path.is_dir():
		issues.append(
			ValidationIssue(code=code, path=str(path), message="required directory is missing")
		)
