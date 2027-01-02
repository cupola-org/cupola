"""Rescores a finished run in the run's saved image, for cupola task oracle --run."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from models import OracleFailureMode, OracleResult, RunResult
from runtime.oracle_runner import DirectOracleRunner
from runtime.task_runner import framework_commit

RUN_RESULT_FILENAME = "result.jsonl"
RESCORE_PREFIX = "oracle_rescore_"
# A UTC time that sorts in time order and has no characters that file names cannot hold.
RESCORE_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
# The task directories whose files the oracle reads. Their hash goes into the rescore file.
ORACLE_SOURCE_DIRS = ("oracles", "refs")


class RescoreError(Exception):
	"""A run that cannot be rescored, with a one-line message for the user."""


@dataclass(frozen=True)
class Rescore:
	"""The result of one rescore and the file that holds it."""

	path: Path
	result: OracleResult


def load_run_result(run_dir: Path) -> RunResult:
	"""Returns the last record in the run directory's result.jsonl.

	Raises:
		RescoreError: run_dir is not a run directory, or its result.jsonl holds no readable record.
	"""
	result_path = run_dir / RUN_RESULT_FILENAME
	if not result_path.is_file():
		raise RescoreError(f"{run_dir} is not a run directory, it has no {RUN_RESULT_FILENAME}")
	lines = [line for line in result_path.read_text(encoding="utf-8").splitlines() if line.strip()]
	if not lines:
		raise RescoreError(f"{result_path} is empty")
	try:
		return RunResult.model_validate_json(lines[-1])
	except ValueError as exc:
		first_line = str(exc).splitlines()[0]
		raise RescoreError(f"{result_path} does not hold a run result, {first_line}") from exc


def require_saved_image(run_result: RunResult, run_dir: Path) -> str:
	"""Returns the run's saved image after checking that Docker still has it.

	Raises:
		RescoreError: The run records no saved image, deleted it after the run, or Docker does not
			have it.
	"""
	image = run_result.runtime.saved_image
	if not image:
		raise RescoreError(f"run {run_dir} records no saved image")
	if run_result.runtime.saved_image_deleted:
		raise RescoreError(f"the saved image {image} of run {run_dir} was deleted after the run")
	try:
		probe = subprocess.run(
			["docker", "image", "inspect", "--format", "{{.Id}}", image],
			capture_output=True,
			text=True,
			timeout=60,
			check=False,
		)
	except (OSError, subprocess.SubprocessError) as exc:
		raise RescoreError(
			f"cannot look up the saved image {image} of run {run_dir}, {exc}"
		) from exc
	if probe.returncode == 0:
		return image
	detail = (probe.stderr or probe.stdout).strip()
	if "no such image" in detail.lower():
		raise RescoreError(f"the saved image {image} of run {run_dir} no longer exists in Docker")
	raise RescoreError(f"cannot look up the saved image {image} of run {run_dir}, {detail}")


def task_files_sha256(task_dir: Path) -> str:
	"""Returns a sha256 over the files in the task's oracles and refs directories.

	Files are taken in order of their path relative to task_dir. Each adds its path and the
	sha256 of its content. Python byte code is left out, since importing the oracles writes it.
	"""
	files: list[tuple[str, Path]] = []
	for name in ORACLE_SOURCE_DIRS:
		root = task_dir / name
		if not root.is_dir():
			continue
		for path in root.rglob("*"):
			relative = path.relative_to(task_dir)
			if "__pycache__" in relative.parts or path.suffix == ".pyc" or not path.is_file():
				continue
			files.append((relative.as_posix(), path))
	digest = hashlib.sha256()
	for relative_name, path in sorted(files):
		content = hashlib.sha256()
		with path.open("rb") as handle:
			for chunk in iter(lambda: handle.read(1 << 20), b""):
				content.update(chunk)
		digest.update(f"{relative_name}\0{content.hexdigest()}\n".encode())
	return digest.hexdigest()


def rescore_path(run_dir: Path, started_at: datetime) -> Path:
	"""Returns a new path for a rescore of the run that started at started_at.

	A second rescore in the same second gets a numbered name, so no file is overwritten.
	"""
	stem = RESCORE_PREFIX + started_at.astimezone(timezone.utc).strftime(RESCORE_TIME_FORMAT)
	path = run_dir / f"{stem}.json"
	number = 2
	while path.exists():
		path = run_dir / f"{stem}_{number}.json"
		number += 1
	return path


def rescore_run(
	run_dir: Path,
	run_result: RunResult,
	*,
	task_dir: Path,
	task: Any,
	saved_image: str,
	framework_root: Path,
	failure_mode: OracleFailureMode = OracleFailureMode.CONTINUE,
) -> Rescore:
	"""Runs the task's oracle in the run's saved image and saves the result in run_dir.

	The checks run in the image the run result names. The oracle writes its own files to a
	temporary directory, so the run's oracle_result.json stays as it is. The saved file holds the
	oracle result with the same fields as oracle_result.json, and a rescore field with the image,
	the times and the version of the oracle.

	Args:
		run_dir: The run directory.
		run_result: The run's record from load_run_result.
		task_dir: The task directory.
		task: The task's loaded specification.
		saved_image: The image from require_saved_image.
		framework_root: The Cupola checkout whose commit is recorded.
		failure_mode: Whether evaluation stops after the first failed phase.
	"""
	started_at = datetime.now(timezone.utc)
	with tempfile.TemporaryDirectory(prefix="cupola_rescore_", ignore_cleanup_errors=True) as tmp:
		result = DirectOracleRunner().execute(
			task_dir,
			runtime_result=run_result,
			output_dir=Path(tmp),
			task=task,
			failure_mode=failure_mode,
		)
	finished_at = datetime.now(timezone.utc)
	record = result.model_dump(mode="json")
	record["rescore"] = {
		"run_dir": str(run_dir),
		"task": run_result.id,
		"saved_image": saved_image,
		"workspace": run_result.workspace_path,
		"workspace_from_host": Path(run_result.workspace_path).exists(),
		"started_at": started_at.isoformat(),
		"finished_at": finished_at.isoformat(),
		"framework": framework_commit(framework_root),
		"task_files_sha256": task_files_sha256(task_dir),
	}
	path = rescore_path(run_dir, started_at)
	with path.open("x", encoding="utf-8") as handle:
		handle.write(json.dumps(record, indent=2) + "\n")
	return Rescore(path=path, result=result)
