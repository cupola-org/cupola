"""task_result.json names the task's artifact/ directory only when the task has one."""

from __future__ import annotations

from pathlib import Path

from runtime.task_runner import recorded_artifact_dir


def test_a_task_without_an_artifact_directory_records_none(tmp_path: Path) -> None:
	assert recorded_artifact_dir(tmp_path) is None


def test_an_empty_artifact_directory_records_none(tmp_path: Path) -> None:
	(tmp_path / "artifact").mkdir()
	assert recorded_artifact_dir(tmp_path) is None


def test_a_bundled_artifact_records_its_directory(tmp_path: Path) -> None:
	(tmp_path / "artifact").mkdir()
	(tmp_path / "artifact" / "run.sh").write_text("echo\n", encoding="utf-8")
	assert recorded_artifact_dir(tmp_path) == str((tmp_path / "artifact").resolve())
