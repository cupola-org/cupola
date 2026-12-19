"""Tests of Cupola's results aggregation, such as the pass ratio, phase score and output reports."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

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
from runtime.reporting import write_run_report


class BenchmarkSummary(BaseModel):
	run_label: str
	model_name: str
	agent_kind: str
	prompt_profile: str
	runtime_mode: str
	selected_tasks: list[str]
	started_at: datetime
	finished_at: datetime
	total_tasks: int
	task_pass_count: int
	task_pass_ratio: float
	total_score: int
	total_expected_score: int
	phase_ratio: float
	status: str


def _summarize(
	task_results,
	selected_refs,
	started_at,
	finished_at,
	*,
	run_label,
	model_name,
	agent_kind,
	prompt_profile,
	runtime_mode,
	expected_scores,
	interrupted,
):
	total_tasks = len(task_results)
	task_pass_count = sum(1 for r in task_results if r.status == TaskStatus.SUCCESS)
	total_score = sum(r.oracle_result.score or 0 for r in task_results)
	total_expected_score = sum(expected_scores.get(r.id) or 0 for r in task_results)
	return BenchmarkSummary(
		run_label=run_label,
		model_name=model_name,
		agent_kind=agent_kind,
		prompt_profile=prompt_profile,
		runtime_mode=runtime_mode,
		selected_tasks=list(selected_refs),
		started_at=started_at,
		finished_at=finished_at,
		total_tasks=total_tasks,
		task_pass_count=task_pass_count,
		task_pass_ratio=(task_pass_count / total_tasks) if total_tasks else 0.0,
		total_score=total_score,
		total_expected_score=total_expected_score,
		phase_ratio=(total_score / total_expected_score) if total_expected_score else 0.0,
		status="interrupted"
		if interrupted
		else ("success" if task_pass_count == total_tasks else "error"),
	)


def render_benchmark_summary_markdown(summary, task_results, *, expected_scores):
	lines = [
		"# Benchmark Summary",
		"",
		"## Tasks",
		"",
		"| Task | Status | Oracle | Score |",
		"| --- | --- | --- | --- |",
	]
	for r in task_results:
		expected = expected_scores.get(r.id)
		score = f"{r.oracle_result.score}/{expected}" if expected is not None else "n/a"
		lines.append(
			f"| `{r.id}` | `{r.status.value}` | `{r.oracle_result.status.value}` | `{score}` |"
		)
	failures = [r for r in task_results if r.status != TaskStatus.SUCCESS]
	if failures:
		lines.extend(["", "## Failures", ""])
		for r in failures:
			lines.append(f"- `{r.id}`")
	return "\n".join(lines) + "\n"


def write_benchmark_outputs(output_dir, task_results, summary, *, expected_scores):
	output_dir.mkdir(parents=True, exist_ok=True)
	results_path = output_dir / "benchmark_results.jsonl"
	summary_path = output_dir / "benchmark_summary.json"
	markdown_path = output_dir / "benchmark_summary.md"

	with results_path.open("w", encoding="utf-8") as f:
		for r in task_results:
			f.write(r.model_dump_json())
			f.write("\n")

	summary_path.write_text(json.dumps(summary.model_dump(mode="json"), indent=2), encoding="utf-8")
	markdown_path.write_text(
		render_benchmark_summary_markdown(summary, task_results, expected_scores=expected_scores),
		encoding="utf-8",
	)
	return str(results_path), str(summary_path), str(markdown_path)


def _now() -> datetime:
	return datetime.now(timezone.utc)


def _run_result(id: str) -> RunResult:
	now = _now()
	return RunResult(
		id=id,
		status=RunStatus.SUCCESS,
		started_at=now,
		finished_at=now,
		duration_ms=0,
		workspace_path="/tmp/workspace",
		output_dir="/tmp/output",
		summary_path="/tmp/summary.txt",
		prompt_profile=PromptProfile.ARTIFACT_EVAL_V1,
		runtime=RuntimeInfo(mode=RuntimeMode.LOCAL),
		agent_kind="mock",
		agent=AgentResult(model="test-model", exit_code=0),
	)


def _task_result(
	id: str,
	*,
	task_status: TaskStatus = TaskStatus.SUCCESS,
	oracle_score: int = 4,
	oracle_status: OracleStatus = OracleStatus.SUCCESS,
) -> TaskRunResult:
	return TaskRunResult(
		status=task_status,
		finished_at=_now(),
		case_dir="/tmp/task",
		artifact_dir="/tmp/artifact",
		output_dir="/tmp/output",
		goal=Goal(
			claim="Test claim for " + id,
			outputs="Evidence.",
			variation="None.",
		),
		runtime_result=_run_result(id),
		oracle_result=OracleResult(status=oracle_status, score=oracle_score),
	)


def _summarize_results(task_results, expected_scores=None):
	if expected_scores is None:
		expected_scores = {r.id: 4 for r in task_results}
	output_dir = Path("/tmp/run-functional-summary")
	output_dir.mkdir(parents=True, exist_ok=True)
	summary = BenchmarkSummary(
		run_label="test-run",
		model_name="test-model",
		agent_kind="mock",
		prompt_profile="artifact-eval-v1",
		runtime_mode="local",
		selected_tasks=[r.id for r in task_results],
		started_at=_now(),
		finished_at=_now(),
		total_tasks=len(task_results),
		task_pass_count=sum(1 for r in task_results if r.status == TaskStatus.SUCCESS),
		task_pass_ratio=(
			sum(1 for r in task_results if r.status == TaskStatus.SUCCESS) / len(task_results)
		)
		if task_results
		else 0.0,
		total_score=sum(r.oracle_result.score or 0 for r in task_results),
		total_expected_score=sum(expected_scores.get(r.id) or 0 for r in task_results),
		phase_ratio=(
			sum(r.oracle_result.score or 0 for r in task_results)
			/ sum(expected_scores.get(r.id) or 0 for r in task_results)
		)
		if sum(expected_scores.get(r.id) or 0 for r in task_results)
		else 0.0,
		status="success"
		if task_results and all(r.status == TaskStatus.SUCCESS for r in task_results)
		else ("success" if not task_results else "error"),
	)
	return summary


def test_all_tasks_pass_ratio_one() -> None:
	results = [_task_result(f"task_{i}") for i in range(3)]
	summary = _summarize_results(results)
	assert summary.task_pass_ratio == 1.0
	assert summary.task_pass_count == 3


def test_all_tasks_pass_total_score() -> None:
	results = [_task_result(f"task_{i}", oracle_score=4) for i in range(3)]
	summary = _summarize_results(results, {r.id: 4 for r in results})
	assert summary.total_score == 12
	assert summary.total_expected_score == 12


def test_partial_pass_ratio() -> None:
	results = [
		_task_result("a", task_status=TaskStatus.SUCCESS, oracle_score=4),
		_task_result(
			"b", task_status=TaskStatus.ERROR, oracle_score=2, oracle_status=OracleStatus.ERROR
		),
		_task_result(
			"c", task_status=TaskStatus.ERROR, oracle_score=0, oracle_status=OracleStatus.ERROR
		),
	]
	summary = _summarize_results(results)
	assert summary.task_pass_count == 1
	assert abs(summary.task_pass_ratio - 1 / 3) < 1e-9


def test_partial_pass_total_score() -> None:
	results = [
		_task_result("a", oracle_score=4),
		_task_result(
			"b", oracle_score=2, task_status=TaskStatus.ERROR, oracle_status=OracleStatus.ERROR
		),
		_task_result(
			"c", oracle_score=0, task_status=TaskStatus.ERROR, oracle_status=OracleStatus.ERROR
		),
	]
	summary = _summarize_results(results)
	assert summary.total_score == 6


def test_empty_task_list_zero_ratio() -> None:
	summary = _summarize_results([])
	assert summary.task_pass_ratio == 0.0
	assert summary.total_tasks == 0
	assert summary.total_score == 0


def test_phase_ratio_computed_correctly() -> None:
	results = [_task_result("a", oracle_score=2), _task_result("b", oracle_score=4)]
	summary = _summarize_results(results, {"a": 4, "b": 4})
	# total_score=6 and total_expected=8 give 0.75.
	assert abs(summary.phase_ratio - 0.75) < 1e-9


def test_status_all_pass_is_success() -> None:
	results = [_task_result("a"), _task_result("b")]
	summary = _summarize_results(results)
	assert summary.status == "success"


def test_status_partial_pass_is_error() -> None:
	results = [
		_task_result("a"),
		_task_result("b", task_status=TaskStatus.ERROR, oracle_status=OracleStatus.ERROR),
	]
	summary = _summarize_results(results)
	assert summary.status == "error"


def test_markdown_contains_all_task_ids() -> None:
	results = [_task_result("egwalker_task"), _task_result("wasabi_task")]
	summary = _summarize_results(results, {r.id: 4 for r in results})
	md = render_benchmark_summary_markdown(
		summary, results, expected_scores={r.id: 4 for r in results}
	)
	assert "egwalker_task" in md
	assert "wasabi_task" in md


def test_markdown_contains_score_column() -> None:
	results = [_task_result("mytask", oracle_score=3)]
	summary = _summarize_results(results, {"mytask": 4})
	md = render_benchmark_summary_markdown(summary, results, expected_scores={"mytask": 4})
	assert "3/4" in md


def test_markdown_contains_summary_header() -> None:
	results = [_task_result("a")]
	summary = _summarize_results(results)
	md = render_benchmark_summary_markdown(summary, results, expected_scores={"a": 4})
	assert "# Benchmark Summary" in md


def test_markdown_failures_section_present_when_failures_exist() -> None:
	results = [
		_task_result("ok"),
		_task_result("fail", task_status=TaskStatus.ERROR, oracle_status=OracleStatus.ERROR),
	]
	summary = _summarize_results(results)
	md = render_benchmark_summary_markdown(
		summary, results, expected_scores={r.id: 4 for r in results}
	)
	assert "## Failures" in md


def test_markdown_failures_section_absent_when_all_pass() -> None:
	results = [_task_result("a"), _task_result("b")]
	summary = _summarize_results(results)
	md = render_benchmark_summary_markdown(
		summary, results, expected_scores={r.id: 4 for r in results}
	)
	assert "## Failures" not in md


def test_write_benchmark_outputs_creates_files(tmp_path: Path) -> None:
	results = [_task_result("a"), _task_result("b")]
	summary = _summarize_results(results, {r.id: 4 for r in results})
	results_path, summary_path, md_path = write_benchmark_outputs(
		tmp_path, results, summary, expected_scores={r.id: 4 for r in results}
	)
	assert Path(results_path).is_file()
	assert Path(summary_path).is_file()
	assert Path(md_path).is_file()


def test_benchmark_results_jsonl_has_one_line_per_task(tmp_path: Path) -> None:
	results = [_task_result(f"task_{i}") for i in range(3)]
	summary = _summarize_results(results)
	results_path, _, _ = write_benchmark_outputs(
		tmp_path, results, summary, expected_scores={r.id: 4 for r in results}
	)
	lines = [line for line in Path(results_path).read_text().splitlines() if line.strip()]
	assert len(lines) == 3


def test_run_report_shows_the_agent_summary_and_message_count(tmp_path: Path) -> None:
	result = _run_result("task-a")
	report = tmp_path / "task-a_report.md"

	write_run_report(report, result)
	text = report.read_text(encoding="utf-8")
	assert "- Agent messages: `unknown`" in text
	assert text.endswith("## Agent Summary\n\n(No summary captured)\n")

	result.agent = AgentResult(model="test-model", exit_code=0, message_count=3, output="All done.")
	write_run_report(report, result)
	text = report.read_text(encoding="utf-8")
	assert "- Agent messages: `3`" in text
	assert text.endswith("## Agent Summary\n\nAll done.\n")


def test_older_run_records_still_load() -> None:
	record = json.loads(_run_result("task-a").model_dump_json())
	record["agent"] = {"model": "m", "exit_code": 0, "message_count": 0, "output": ""}

	assert RunResult.model_validate(record).agent.message_count == 0
