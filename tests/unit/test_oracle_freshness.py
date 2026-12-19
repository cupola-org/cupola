"""Tests for WrittenDuringRunCheck and read_mtime."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from evaluator.oracles.freshness import (
	NoShippedCopiesCheck,
	WrittenDuringRunCheck,
	read_mtime,
	read_sha256,
	run_start,
)
from evaluator.oracles.oracle_checks_runtime import (
	LocalRuntimeCheckExecutor,
	OraclePath,
	RuntimePath,
)
from evaluator.oracles.process import ProcResult
from models import OracleConfig, OracleInput, RunResult


class _BadStatExecutor(LocalRuntimeCheckExecutor):
	"""Answers every command with output that is not a time."""

	def run_process_capture(
		self,
		*,
		cmd: str | Sequence[str],
		cwd: OraclePath | None,
		env: Mapping[str, str] | None,
		timeout_seconds: float,
		use_shell: bool = False,
		capture_limit_chars: int = 0,
		drain_after_kill: bool = False,
		encoding: str | None = None,
		on_chunk: Callable[[str, str], None] | None = None,
	) -> ProcResult:
		return ProcResult(returncode=0, stdout="not a time\n", stderr="", timed_out=False)


def _write(path: Path, text: str, mtime: float | None = None) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	if mtime is not None:
		os.utime(path, (mtime, mtime))


def _check(started_at: datetime | None) -> WrittenDuringRunCheck:
	return WrittenDuringRunCheck(
		name="fresh",
		label="out/a.csv",
		path=RuntimePath.from_parts("out/a.csv"),
		started_at=started_at,
	)


def test_file_older_than_run_start_fails(tmp_path: Path) -> None:
	start = datetime.now(timezone.utc)
	_write(tmp_path / "out/a.csv", "x,y\n1,2\n", (start - timedelta(hours=1)).timestamp())

	result = _check(start).check(LocalRuntimeCheckExecutor(default_cwd=tmp_path))

	assert not result.ok
	assert "before the run started" in result.message


def test_identical_file_rewritten_during_run_passes(tmp_path: Path) -> None:
	start = datetime.now(timezone.utc) - timedelta(seconds=5)
	_write(tmp_path / "out/a.csv", "x,y\n1,2\n", (start - timedelta(hours=1)).timestamp())
	_write(tmp_path / "out/a.csv", "x,y\n1,2\n")

	result = _check(start).check(LocalRuntimeCheckExecutor(default_cwd=tmp_path))

	assert result.ok, result.message


def test_file_written_in_the_start_second_passes(tmp_path: Path) -> None:
	start = datetime(2026, 1, 1, 0, 0, 10, 900000, tzinfo=timezone.utc)
	_write(tmp_path / "out/a.csv", "x\n1\n", start.timestamp() - 0.5)

	assert _check(start).check(LocalRuntimeCheckExecutor(default_cwd=tmp_path)).ok


def test_missing_file_fails(tmp_path: Path) -> None:
	result = _check(datetime.now(timezone.utc)).check(
		LocalRuntimeCheckExecutor(default_cwd=tmp_path)
	)

	assert not result.ok
	assert "cannot read the modification time" in result.message


def test_unknown_run_start_fails(tmp_path: Path) -> None:
	_write(tmp_path / "out/a.csv", "x\n1\n")

	result = _check(None).check(LocalRuntimeCheckExecutor(default_cwd=tmp_path))

	assert not result.ok
	assert "no run start" in result.message


def test_read_mtime_rejects_output_that_is_not_a_time(tmp_path: Path) -> None:
	with pytest.raises(OSError, match="cannot read the modification time"):
		read_mtime(RuntimePath.from_parts("a.csv"), _BadStatExecutor(default_cwd=tmp_path))


def test_run_start_comes_from_the_run_result(tmp_path: Path) -> None:
	config = OracleConfig()
	started_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

	def context(run: RunResult | None) -> OracleInput:
		return OracleInput(
			task_dir=tmp_path,
			artifact_dir=tmp_path / "artifact",
			workspace_dir=tmp_path,
			output_dir=tmp_path / "output",
			oracle_targets=config.targets,
			oracle_phase_targets=config.phase_targets,
			runtime_result=run,
		)

	assert run_start(context(RunResult.model_construct(started_at=started_at))) == started_at
	assert run_start(context(None)) is None


def _sha256(text: str) -> str:
	return hashlib.sha256(text.encode()).hexdigest()


def test_shipped_copy_fails_and_new_output_passes(tmp_path: Path) -> None:
	_write(tmp_path / "data/results/a.csv", "x\n1\n")
	_write(tmp_path / "data/results/b.csv", "x\n7\n")
	shipped = {
		"results/a.csv": _sha256("x\n1\n"),
		"results/b.csv": _sha256("x\n2\n"),
		"results/missing.csv": _sha256("x\n3\n"),
	}
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)
	check = NoShippedCopiesCheck(
		name="shipped", root=RuntimePath.from_parts("data"), shipped=shipped
	)

	copied = check.check(executor)
	_write(tmp_path / "data/results/a.csv", "x\n5\n")
	fresh = check.check(executor)

	assert not copied.ok
	assert "results/a.csv" in copied.message
	assert "results/b.csv" not in copied.message
	assert fresh.ok, fresh.message


def test_read_sha256_skips_missing_files_and_directories(tmp_path: Path) -> None:
	_write(tmp_path / "data/a.bin", "abc")
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)

	found = read_sha256(RuntimePath.from_parts("data"), ["a.bin", "gone.bin"], executor)
	absent = read_sha256(RuntimePath.from_parts("nowhere"), ["a.bin"], executor)

	assert found == {"a.bin": _sha256("abc")}
	assert absent == {}


def test_read_sha256_reads_every_line_of_a_long_listing(tmp_path: Path) -> None:
	names = [f"results/run-{index:04d}.csv" for index in range(500)]
	for name in names:
		_write(tmp_path / name, name)

	found = read_sha256(tmp_path, names, LocalRuntimeCheckExecutor(default_cwd=tmp_path))

	assert found == {name: _sha256(name) for name in names}
