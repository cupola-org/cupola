"""Tests cupola task oracle --run without Docker. The oracle and the image lookup are replaced."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from cli import _build_parser, cli_main
from models import (
	AgentResult,
	OraclePhaseResult,
	OracleResult,
	OracleStatus,
	PromptProfile,
	RunResult,
	RunStatus,
	RuntimeInfo,
	RuntimeMode,
)
from runtime import oracle_rescore
from runtime.oracle_rescore import RESCORE_PREFIX, rescore_path, task_files_sha256

_IMAGE = "run-snapshots:0123456789ab"

_TASK_TOML = """\
id = "{task_id}"

[goal]
claim = "Unit test fixture."
outputs = "None."
variation = "None."

[run]
id = "{task_id}"
[run.runtime]
mode = "docker"

[oracle]
expected_score = 4
"""


def _make_task(root: Path, task_id: str) -> Path:
	task_dir = root / "aebench" / task_id
	(task_dir / "oracles").mkdir(parents=True)
	(task_dir / "refs").mkdir()
	(task_dir / "task.toml").write_text(_TASK_TOML.format(task_id=task_id), encoding="utf-8")
	(task_dir / "oracles" / "phases.py").write_text("PHASES = 4\n", encoding="utf-8")
	(task_dir / "refs" / "expected.txt").write_text("42\n", encoding="utf-8")
	return task_dir


def _write_run(
	run_dir: Path,
	*,
	task_id: str = "rescore_task",
	mode: RuntimeMode = RuntimeMode.DOCKER,
	saved_image: str | None = _IMAGE,
	saved_image_deleted: bool = False,
) -> RunResult:
	now = datetime.now(timezone.utc)
	run_result = RunResult(
		id=task_id,
		status=RunStatus.SUCCESS,
		started_at=now,
		finished_at=now,
		duration_ms=0,
		workspace_path=str(run_dir.parent / "workspace"),
		output_dir=str(run_dir),
		summary_path=str(run_dir / "summary.md"),
		prompt_profile=PromptProfile.ARTIFACT_EVAL_V1,
		runtime=RuntimeInfo(
			mode=mode,
			image=None if mode == RuntimeMode.LOCAL else "agent-env:latest",
			workspace_mount="/repo",
			saved_image=saved_image,
			saved_image_deleted=saved_image_deleted,
		),
		agent_kind="mock",
		agent=AgentResult(model="test-model", exit_code=0),
	)
	run_dir.mkdir(parents=True, exist_ok=True)
	(run_dir / "result.jsonl").write_text(run_result.model_dump_json() + "\n", encoding="utf-8")
	(run_dir / "oracle_result.json").write_text('{"score": 4}\n', encoding="utf-8")
	return run_result


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
	"""Builds a project with two tasks and makes its root the current directory."""
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	root = tmp_path / "project"
	root.mkdir()
	(root / "cupola.toml").write_text("", encoding="utf-8")
	_make_task(root, "rescore_task")
	_make_task(root, "other_task")
	monkeypatch.chdir(root)
	return root


class _FakeDocker:
	"""Answers docker image inspect for a set of images, and records the calls."""

	def __init__(self, images: set[str], *, stderr: str | None = None) -> None:
		self.images = images
		self.stderr = stderr
		self.calls: list[list[str]] = []

	def __call__(self, cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
		self.calls.append(cmd)
		image = cmd[-1]
		if image in self.images:
			return subprocess.CompletedProcess(cmd, 0, stdout="sha256:abc\n", stderr="")
		stderr = self.stderr or f"Error response from daemon: No such image: {image}\n"
		return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=stderr)


class _FakeOracle:
	"""Returns a fixed oracle result, and records the arguments it got."""

	def __init__(self) -> None:
		self.calls: list[dict[str, Any]] = []

	def __call__(self, task_dir: Path, **kwargs: Any) -> OracleResult:
		self.calls.append({"task_dir": task_dir, **kwargs})
		return OracleResult(
			status=OracleStatus.SUCCESS,
			score=4,
			summary="Passed 4/4 phases.",
			phases=[OraclePhaseResult(phase="env_setup", status=OracleStatus.SUCCESS)],
		)


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> _FakeDocker:
	fake = _FakeDocker({_IMAGE})
	monkeypatch.setattr(oracle_rescore.subprocess, "run", fake)
	return fake


@pytest.fixture
def oracle(monkeypatch: pytest.MonkeyPatch) -> _FakeOracle:
	fake = _FakeOracle()
	monkeypatch.setattr(
		oracle_rescore.DirectOracleRunner,
		"execute",
		lambda _self, task_dir, **kwargs: fake(task_dir, **kwargs),
	)
	monkeypatch.setattr(oracle_rescore, "framework_commit", lambda _root: {"commit": "c0ffee"})
	return fake


def test_run_and_workspace_dir_cannot_be_combined(capsys: pytest.CaptureFixture[str]) -> None:
	with pytest.raises(SystemExit) as excinfo:
		_build_parser().parse_args(["task", "oracle", "--run", "r", "--workspace-dir", "w"])

	assert excinfo.value.code == 2
	assert "not allowed with argument --run" in capsys.readouterr().err


def test_task_is_optional_with_run() -> None:
	args = _build_parser().parse_args(["task", "oracle", "--run", "some/run"])

	assert args.run == "some/run"
	assert args.task_ref is None


def test_task_oracle_needs_a_task_or_a_run(capsys: pytest.CaptureFixture[str]) -> None:
	assert cli_main(["task", "oracle"]) == 2

	assert capsys.readouterr().err == "error: name a task, or a run directory with --run\n"


def test_run_rejects_output_dir(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
	run_dir = project / "run"
	_write_run(run_dir)

	assert cli_main(["task", "oracle", "--run", str(run_dir), "--output-dir", "out"]) == 2

	assert "--output-dir cannot be used with --run" in capsys.readouterr().err
	assert not (project / "out").exists()


def test_without_run_a_result_jsonl_in_output_dir_is_ignored(
	project: Path, oracle: _FakeOracle
) -> None:
	output_dir = project / "out"
	_write_run(output_dir)

	assert cli_main(["task", "oracle", "rescore_task", "--output-dir", str(output_dir)]) == 0

	assert oracle.calls[-1]["runtime_result"] is None


def test_a_directory_without_result_jsonl_is_not_a_run(
	project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	assert cli_main(["task", "oracle", "--run", str(project)]) == 2

	assert capsys.readouterr().err == (
		f"error: {project} is not a run directory, it has no result.jsonl\n"
	)


def test_an_unreadable_result_jsonl_is_an_error(
	project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	run_dir = project / "run"
	run_dir.mkdir()
	(run_dir / "result.jsonl").write_text('{"id": "rescore_task"}\n', encoding="utf-8")

	assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 2

	err = capsys.readouterr().err
	assert err.startswith(f"error: {run_dir / 'result.jsonl'} does not hold a run result, ")
	assert err.count("\n") == 1


def test_a_run_without_a_saved_image_is_an_error(
	project: Path, docker: _FakeDocker, oracle: _FakeOracle, capsys: pytest.CaptureFixture[str]
) -> None:
	run_dir = project / "run"
	_write_run(run_dir, mode=RuntimeMode.LOCAL, saved_image=None)

	assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 2

	assert capsys.readouterr().err == f"error: run {run_dir} records no saved image\n"
	assert oracle.calls == []
	assert docker.calls == []


def test_a_removed_saved_image_is_an_error(
	project: Path, docker: _FakeDocker, oracle: _FakeOracle, capsys: pytest.CaptureFixture[str]
) -> None:
	run_dir = project / "run"
	_write_run(run_dir, saved_image="run-snapshots:000000000000")

	assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 2

	assert capsys.readouterr().err == (
		f"error: the saved image run-snapshots:000000000000 of run {run_dir} "
		"no longer exists in Docker\n"
	)
	assert oracle.calls == []
	assert list(run_dir.glob(f"{RESCORE_PREFIX}*")) == []


def test_a_saved_image_deleted_after_the_run_is_an_error(
	project: Path, docker: _FakeDocker, oracle: _FakeOracle, capsys: pytest.CaptureFixture[str]
) -> None:
	run_dir = project / "run"
	_write_run(run_dir, saved_image_deleted=True)

	assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 2

	assert capsys.readouterr().err == (
		f"error: the saved image {_IMAGE} of run {run_dir} was deleted after the run\n"
	)
	assert oracle.calls == []
	assert docker.calls == []


def test_a_docker_failure_is_not_reported_as_a_removed_image(
	project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
	fake = _FakeDocker(set(), stderr="Cannot connect to the Docker daemon\n")
	monkeypatch.setattr(oracle_rescore.subprocess, "run", fake)
	run_dir = project / "run"
	_write_run(run_dir)

	assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 2

	assert capsys.readouterr().err == (
		f"error: cannot look up the saved image {_IMAGE} of run {run_dir}, "
		"Cannot connect to the Docker daemon\n"
	)


def test_a_task_that_is_not_the_runs_task_is_an_error(
	project: Path, docker: _FakeDocker, oracle: _FakeOracle, capsys: pytest.CaptureFixture[str]
) -> None:
	run_dir = project / "run"
	_write_run(run_dir)

	assert cli_main(["task", "oracle", "other_task", "--run", str(run_dir)]) == 2

	assert capsys.readouterr().err == (
		f"error: task other_task is not the task rescore_task of run {run_dir}\n"
	)
	assert oracle.calls == []


def test_rescore_saves_a_new_file_in_the_run_directory(
	project: Path, docker: _FakeDocker, oracle: _FakeOracle, capsys: pytest.CaptureFixture[str]
) -> None:
	run_dir = project / "run"
	run_result = _write_run(run_dir)

	assert cli_main(["task", "oracle", "rescore_task", "--run", str(run_dir)]) == 0

	rescores = sorted(run_dir.glob(f"{RESCORE_PREFIX}*.json"))
	assert len(rescores) == 1
	assert re.fullmatch(r"oracle_rescore_\d{8}T\d{6}Z\.json", rescores[0].name)
	out = capsys.readouterr().out
	assert out.startswith(f"Run: {run_dir}\nImage: {_IMAGE}\n")
	assert out.endswith(f"Saved: {rescores[0]}\nScore: 4/4\n")

	record = json.loads(rescores[0].read_text(encoding="utf-8"))
	rescore = record.pop("rescore")
	assert OracleResult.model_validate(record).score == 4
	assert rescore["saved_image"] == _IMAGE
	assert rescore["task"] == "rescore_task"
	assert rescore["run_dir"] == str(run_dir)
	assert rescore["framework"] == {"commit": "c0ffee"}
	assert rescore["task_files_sha256"] == task_files_sha256(project / "aebench" / "rescore_task")
	assert datetime.fromisoformat(rescore["started_at"]) <= datetime.fromisoformat(
		rescore["finished_at"]
	)

	call = oracle.calls[0]
	assert call["task_dir"] == project / "aebench" / "rescore_task"
	assert call["runtime_result"] == run_result
	assert call["output_dir"] != run_dir
	assert (run_dir / "oracle_result.json").read_text(encoding="utf-8") == '{"score": 4}\n'


def test_a_second_rescore_keeps_the_first(
	project: Path, docker: _FakeDocker, oracle: _FakeOracle
) -> None:
	run_dir = project / "run"
	_write_run(run_dir)

	assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 0
	assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 0

	assert len(list(run_dir.glob(f"{RESCORE_PREFIX}*.json"))) == 2


def test_rescore_path_sorts_by_time_and_never_reuses_a_name(tmp_path: Path) -> None:
	started = datetime(2026, 12, 14, 15, 30, 12, tzinfo=timezone.utc)

	first = rescore_path(tmp_path, started)
	first.write_text("{}", encoding="utf-8")
	second = rescore_path(tmp_path, started)
	second.write_text("{}", encoding="utf-8")
	later = rescore_path(tmp_path, started.replace(second=13))

	assert first.name == "oracle_rescore_20261214T153012Z.json"
	assert second.name == "oracle_rescore_20261214T153012Z_2.json"
	assert sorted(p.name for p in (later, second, first)) == [first.name, second.name, later.name]


def test_task_files_sha256_follows_oracles_and_refs_only(tmp_path: Path) -> None:
	task_dir = _make_task(tmp_path, "hashed")
	before = task_files_sha256(task_dir)

	(task_dir / "oracles" / "__pycache__").mkdir()
	(task_dir / "oracles" / "__pycache__" / "phases.cpython-312.pyc").write_bytes(b"\0")
	(task_dir / "README.md").write_text("notes\n", encoding="utf-8")
	assert task_files_sha256(task_dir) == before

	(task_dir / "refs" / "expected.txt").write_text("43\n", encoding="utf-8")
	changed_ref = task_files_sha256(task_dir)
	assert changed_ref != before

	(task_dir / "refs" / "expected.txt").rename(task_dir / "refs" / "renamed.txt")
	assert task_files_sha256(task_dir) != changed_ref
