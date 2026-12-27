"""Tests of cupola task noop, its harness, score extraction, table and CSV."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

import runtime.noop as noop_module
from cli import _print_noop_row, cli_main
from constants import NOOP_AGENT
from models import (
	AgentResult,
	Goal,
	OracleResult,
	OracleStatus,
	PromptProfile,
	RunResult,
	RunStatus,
	RuntimeInfo,
	RuntimeMode,
	TaskRunResult,
	TaskStatus,
)
from runtime.agents import TraceFormat, load_agent
from runtime.noop import (
	NoopRow,
	noop_options,
	phase_scores,
	render_table,
	run_noop,
	summary_path,
	write_summary_csv,
)
from runtime.reporting import write_benchmark_outputs

_ROWS = [
	NoopRow("asplos24_gaia", (1, 0, 1, 0)),
	NoopRow("eurosys24_decarbonization_potential", (0, 0, 1, 0)),
	NoopRow("eurosys25_sebs_flow", None, error="RuntimeError: image build failed"),
]


def _oracle_result(path: Path, phases: dict[str, str]) -> Path:
	path.write_text(
		json.dumps(
			{
				"status": "error",
				"score": 1,
				"phases": [{"phase": name, "status": status} for name, status in phases.items()],
			}
		),
		encoding="utf-8",
	)
	return path


# The harness


def test_noop_harness_declares_nothing() -> None:
	agent = load_agent(NOOP_AGENT)
	assert agent.config.description
	assert agent.config.requires == []
	assert agent.config.secrets == []
	assert agent.config.trace_format == TraceFormat.RAW


def test_noop_harness_exits_0_without_output() -> None:
	script = load_agent(NOOP_AGENT).directory / "agent.sh"
	result = subprocess.run(["bash", str(script)], capture_output=True, text=True, check=False)
	assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_agent_list_shows_the_noop_harness(capsys: pytest.CaptureFixture[str]) -> None:
	assert cli_main(["agent", "list"]) == 0
	lines = capsys.readouterr().out.splitlines()
	assert any(line.startswith(f"{NOOP_AGENT:<20} ") for line in lines)


# Scores


def test_phase_scores_count_only_passed_phases(tmp_path: Path) -> None:
	path = _oracle_result(
		tmp_path / "oracle_result.json",
		{
			"env_setup": "success",
			"artifact_build": "error",
			"benchmark_prep": "success",
			"experiment_runs": "pending",
		},
	)
	assert phase_scores(path) == (1, 0, 1, 0)


def test_phase_scores_of_an_oracle_that_failed_are_0(tmp_path: Path) -> None:
	path = _oracle_result(tmp_path / "oracle_result.json", {})
	assert phase_scores(path) == (0, 0, 0, 0)


# Table and CSV


def test_table_has_the_exact_layout() -> None:
	assert render_table(_ROWS) == (
		"                task  ev  ab  bp  er  total\n"
		"       asplos24_gaia   1   0   1   0      2\n"
		"eurosys24_decarboniz   0   0   1   0      1\n"
		" eurosys25_sebs_flow  er  er  er  er     er\n"
		"\n"
		"eurosys25_sebs_flow: RuntimeError: image build failed\n"
	)


def test_csv_has_full_names_and_error_rows(tmp_path: Path) -> None:
	path = tmp_path / "noop_summary.csv"
	write_summary_csv(_ROWS, path)
	assert path.read_text(encoding="utf-8") == (
		"task,env_setup,artifact_build,benchmark_prep,experiment_runs,total\n"
		"asplos24_gaia,1,0,1,0,2\n"
		"eurosys24_decarbonization_potential,0,0,1,0,1\n"
		"eurosys25_sebs_flow,,,,,error\n"
	)


def test_summary_goes_to_the_cache_outside_the_task_runs_directory(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setenv("HOME", str(tmp_path))
	started = datetime(2026, 12, 20, 4, 5, 6, 7, tzinfo=timezone.utc)
	assert summary_path(started) == (
		tmp_path / ".cache" / "cupola" / "noop" / "2026-12-20_04-05-06_000007" / "noop_summary.csv"
	)


# Runs


def _task(root: Path, mode: str) -> Path:
	task_dir = root / f"{mode}_task"
	(task_dir / "artifact").mkdir(parents=True)
	(task_dir / "oracles").mkdir()
	(task_dir / "oracles" / "phases.py").write_text("", encoding="utf-8")
	(task_dir / "artifact" / "README.md").write_text("readme\n", encoding="utf-8")
	(task_dir / "task.toml").write_text(
		f'id = "{mode}_task"\n\n[goal]\nclaim = "c"\noutputs = "o"\nvariation = "v"\n\n'
		f'[run]\nid = "{mode}_task"\n\n[run.runtime]\nmode = "{mode}"\n\n'
		'[upstream]\nsource_type = "local"\npath = "artifact"\n',
		encoding="utf-8",
	)
	return task_dir


@pytest.mark.parametrize(("mode", "monitored"), [("docker", True), ("local", False)])
def test_options_monitor_docker_runs_and_allow_the_host(
	tmp_path: Path, mode: str, monitored: bool
) -> None:
	options = noop_options(_task(tmp_path, mode), keep_image=False)
	assert options.agent_type == NOOP_AGENT
	assert options.monitor_commands is monitored
	assert options.allow_host_docker and options.allow_unsafe_local
	assert options.cleanup_workspace and options.delete_image
	assert not options.oracle_fail_fast
	assert not noop_options(_task(tmp_path / "keep", mode), keep_image=True).delete_image


def _task_run_result(output_dir: Path, *, error: str | None = None) -> TaskRunResult:
	now = datetime.now(timezone.utc)
	return TaskRunResult(
		status=TaskStatus.ERROR,
		finished_at=now,
		case_dir="/tmp/task",
		artifact_dir="/tmp/artifact",
		output_dir=str(output_dir),
		goal=Goal(claim="c", outputs="o", variation="v"),
		runtime_result=RunResult(
			id="t",
			status=RunStatus.SUCCESS if error is None else RunStatus.ERROR,
			started_at=now,
			finished_at=now,
			duration_ms=0,
			workspace_path="/tmp/workspace",
			output_dir=str(output_dir),
			summary_path="/tmp/summary.md",
			prompt_profile=PromptProfile.ARTIFACT_EVAL_V1,
			runtime=RuntimeInfo(mode=RuntimeMode.DOCKER),
			agent_kind=NOOP_AGENT,
			agent=AgentResult(model="none", exit_code=0),
			error=error,
		),
		oracle_result=OracleResult(status=OracleStatus.PENDING, score=0),
	)


def _fake_run_task(monkeypatch: pytest.MonkeyPatch, result: TaskRunResult | Exception) -> None:
	def run_task(*_args: Any, **_kwargs: Any) -> TaskRunResult:
		if isinstance(result, Exception):
			raise result
		return result

	monkeypatch.setattr(noop_module, "run_task", run_task)


def test_run_reads_the_scores_from_the_run_directory(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_oracle_result(tmp_path / "oracle_result.json", {"benchmark_prep": "success"})
	_fake_run_task(monkeypatch, _task_run_result(tmp_path))
	row = run_noop(None, "t", _task(tmp_path, "docker"))  # type: ignore[arg-type]
	assert row == NoopRow("t", (0, 0, 1, 0), output_dir=tmp_path)


def test_run_without_an_oracle_result_could_not_happen(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_run_task(monkeypatch, _task_run_result(tmp_path, error="RuntimeError: no image\nmore"))
	row = run_noop(None, "t", _task(tmp_path, "docker"))  # type: ignore[arg-type]
	assert row == NoopRow("t", None, error="RuntimeError: no image", output_dir=tmp_path)


def test_run_that_raises_could_not_happen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	_fake_run_task(monkeypatch, ValueError("bad task"))
	row = run_noop(None, "t", _task(tmp_path, "docker"))  # type: ignore[arg-type]
	assert row == NoopRow("t", None, error="ValueError: bad task")


@pytest.mark.parametrize("args", [[], ["some_task", "--all"]])
def test_noop_takes_one_task_or_all(args: list[str], capsys: pytest.CaptureFixture[str]) -> None:
	assert cli_main(["task", "noop", *args]) == 2
	assert capsys.readouterr().err == "error: name one task, or pass --all\n"


def test_each_run_ends_with_its_phases_and_score(capsys: pytest.CaptureFixture[str]) -> None:
	_print_noop_row(NoopRow("t", (1, 0, 1, 0)))
	assert capsys.readouterr().out == (
		"Phases passed: env_setup, benchmark_prep\nOracle score: 2\n"
	)


def test_a_run_that_could_not_happen_ends_with_its_error(
	capsys: pytest.CaptureFixture[str],
) -> None:
	_print_noop_row(NoopRow("t", None, error="clone failed"))
	assert capsys.readouterr().out == "Error: clone failed\n"


# Benchmark summary


def test_benchmark_summary_leaves_out_noop_runs(tmp_path: Path) -> None:
	real = _task_run_result(tmp_path)
	real.runtime_result.agent_kind = "claude"
	results = [real, _task_run_result(tmp_path)]
	results_path, _, markdown_path = write_benchmark_outputs(
		tmp_path, results, OracleResult(status=OracleStatus.SUCCESS), expected_scores={}
	)
	assert len(Path(results_path).read_text(encoding="utf-8").splitlines()) == 1
	assert Path(markdown_path).read_text(encoding="utf-8").count("| `t` |") == 1
