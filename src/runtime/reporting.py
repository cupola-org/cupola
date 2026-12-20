from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from constants import (
	INFRA_LOG_BASENAME,
	LOG_BASENAME_TEMPLATE,
	MONITOR_DIRNAME,
	NOOP_AGENT,
	PROGRESS_LOG_BASENAME,
	PROMPT_BASENAME_TEMPLATE,
	RENDERED_LOG_BASENAME,
	RUNNER_LOG_BASENAME,
	TOOL_OUTPUT_DIRNAME,
	TRANSCRIPT_BASENAME,
)
from models import (
	FileEventsInfo,
	HostDockerInfo,
	PromptBundle,
	RunResult,
	RuntimeInfo,
	TaskRunResult,
	TrackedFilesCheck,
)
from utils import safe_name


@dataclass(frozen=True, slots=True)
class RunPaths:
	log_path: Path
	report_path: Path
	prompt_path: Path
	transcript_path: Path
	rendered_log_path: Path
	runner_log_path: Path
	infra_log_path: Path
	progress_log_path: Path
	tool_output_dir: Path


def snapshot_status(runtime: RuntimeInfo) -> str:
	"""After a failed snapshot, whether the agent's container survived to retry it."""
	if runtime.container_removed or runtime.container_id is None:
		return "failed; the container was removed"
	return (
		f"failed; container `{runtime.container_id}` was kept "
		f"(retry: `docker commit {runtime.container_id} <tag>`, "
		f"then remove it: `docker rm {runtime.container_id}`)"
	)


def saved_image_status(runtime: RuntimeInfo) -> str:
	"""The saved image's tag, and whether it was deleted after the run."""
	if runtime.saved_image_deleted:
		return f"`{runtime.saved_image}` (deleted after the run)"
	return f"`{runtime.saved_image}`"


def run_paths_for(output_dir: Path, safe_id: str) -> RunPaths:
	return RunPaths(
		log_path=output_dir / LOG_BASENAME_TEMPLATE.format(safe_id=safe_id),
		report_path=output_dir / f"{safe_id}_report.md",
		prompt_path=output_dir / PROMPT_BASENAME_TEMPLATE.format(safe_id=safe_id),
		transcript_path=output_dir / TRANSCRIPT_BASENAME,
		rendered_log_path=output_dir / RENDERED_LOG_BASENAME,
		runner_log_path=output_dir / RUNNER_LOG_BASENAME,
		infra_log_path=output_dir / INFRA_LOG_BASENAME,
		progress_log_path=output_dir / PROGRESS_LOG_BASENAME,
		tool_output_dir=output_dir / TOOL_OUTPUT_DIRNAME,
	)


def task_output_dir(task_id: str, *, root: Path, explicit: Path | None = None) -> Path:
	if explicit is not None:
		out = explicit.expanduser().resolve()
	else:
		stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S_%f")
		out = (root / safe_name(task_id) / stamp).resolve()
	out.mkdir(parents=True, exist_ok=True)
	return out


def monitor_trace_dir(task_id: str, *, root: Path, run_token: str) -> Path:
	return (root / safe_name(task_id) / MONITOR_DIRNAME / run_token).resolve()


def write_prompt_file(prompt_path: Path, prompt_bundle: PromptBundle) -> None:
	prompt_path.parent.mkdir(parents=True, exist_ok=True)
	prompt_path.write_text(
		"# Prompt Bundle\n\n"
		f"- Profile: `{prompt_bundle.profile.value}`\n\n"
		"## System Prompt\n\n"
		f"{prompt_bundle.system_prompt}\n\n"
		"## Initial Prompt\n\n"
		f"{prompt_bundle.initial_prompt}\n",
		encoding="utf-8",
	)


def append_run_result(output_dir: Path, result: RunResult) -> None:
	output_dir.mkdir(parents=True, exist_ok=True)
	with (output_dir / "result.jsonl").open("a", encoding="utf-8") as handle:
		handle.write(result.model_dump_json())
		handle.write("\n")


def write_task_result(output_dir: Path, result: TaskRunResult) -> Path:
	path = output_dir / "task_result.json"
	path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
	return path


def _append_jsonl(path: Path, record: Any) -> None:
	with path.open("a", encoding="utf-8") as handle:
		handle.write(record.model_dump_json())
		handle.write("\n")


def _write_jsonl(path: Path, records: Sequence[Any]) -> None:
	with path.open("w", encoding="utf-8") as handle:
		for record in records:
			handle.write(record.model_dump_json())
			handle.write("\n")


def write_run_report(report_path: Path, result: RunResult) -> None:
	"""Writes the Markdown report for one run to report_path.

	It lists the run's status with the agent's failure cause, its timings, runtime and agent. When
	the command monitor recorded them, it adds sections for the artifact files, the container
	system files, the workdir snapshots and the file events, and for a task that uses the host
	Docker daemon, what the run left there. The report ends with the run's error, if there is one, and the agent's last
	message as its summary.
	"""
	report_path.parent.mkdir(parents=True, exist_ok=True)
	runtime = result.runtime
	messages = result.agent.message_count
	breakdown = (
		", ".join(f"{name}={ms} ms" for name, ms in sorted(result.prepare_breakdown_ms.items()))
		or "n/a"
	)
	lines = [
		f"# AE Report: {result.id}",
		"",
		f"- Status: {status_text(result.status.value, result)}",
		f"- Started: `{result.started_at.isoformat()}`",
		f"- Finished: `{result.finished_at.isoformat()}`",
		f"- Prepare duration: `{result.prepare_duration_ms} ms`",
		f"- Prepare breakdown: `{breakdown}`",
		f"- Execution duration: `{result.duration_ms} ms`",
		f"- Workspace: `{result.workspace_path}`",
		f"- Runtime mode: `{runtime.mode.value}`",
		f"- Runtime image: `{runtime.image}`",
		f"- Container ID: `{runtime.container_id}`",
		f"- Saved image: {saved_image_status(runtime)}",
		*(
			[f"- Saved image includes workspace at `{runtime.workspace_mount}`"]
			if runtime.workspace_in_snapshot and not runtime.saved_image_deleted
			else []
		),
		f"- Container stopped: `{runtime.container_stopped}`",
		*([f"- Snapshot: {snapshot_status(runtime)}"] if runtime.snapshot_failed else []),
		f"- Agent harness: `{result.agent_kind}`",
		f"- Agent model: `{result.agent.model}`",
		f"- Agent reasoning effort: `{result.agent.reasoning_effort or 'default'}`",
		f"- Agent exit code: `{result.agent.exit_code}`",
		f"- Agent turns: `{'unknown' if messages is None else messages}`",
		*(
			[f"- Commands running at monitor stop: `{result.command_monitor.in_flight_at_stop}`"]
			if result.command_monitor
			else []
		),
	]
	tracked = result.command_monitor.tracked_files if result.command_monitor else None
	if tracked is not None:
		lines.extend(
			[
				"",
				"## Artifact Files",
				"",
				f"- Tracked: `{tracked.tracked}`",
				f"- Modified: `{tracked.modified_count}`",
				f"- Deleted: `{tracked.deleted_count}`",
				f"- Mode changed: `{tracked.mode_changed_count}`",
				*(
					[f"- Unreadable: `{tracked.unreadable_count}`"]
					if tracked.unreadable_count
					else []
				),
				*_removed_line(tracked),
				f"- Diff: `{tracked.diff_path}`",
			]
		)
	final = result.command_monitor.final_content if result.command_monitor else None
	if final is not None:
		if final.diff_path is not None:
			lines.append(
				f"- Final diff: `{final.diff_path}` (`{final.files}` files, "
				f"`{final.omitted}` omitted)"
			)
		if final.error is not None:
			lines.append(f"- Final workspace capture failed: `{final.error}`")
	system = result.command_monitor.system_files if result.command_monitor else None
	if system is not None:
		lines.extend(
			[
				"",
				"## Container System Files",
				"",
				f"- Changed paths: `{system.changed}`",
				f"- Executables: `{system.executables_count}`",
				f"- Python startup hooks: `{system.python_startup_count}`",
				f"- /etc: `{system.etc_count}`",
				f"- Diff: `{system.diff_path}`",
			]
		)
	snapshots = result.command_monitor.workdir_snapshots if result.command_monitor else None
	if snapshots is not None:
		lines.extend(
			[
				"",
				"## Workdir Snapshots",
				"",
				f"- Taken: `{snapshots.count}`",
				f"- Before tool calls: `{snapshots.tool_count}`",
				f"- Failed: `{snapshots.failed_count}`",
				f"- Final snapshot: `{'ok' if snapshots.final_ok else 'missing'}`",
				f"- Snapshots: `{snapshots.snapshot_dir}`",
				f"- Index: `{snapshots.index_path}`",
			]
		)
	events = result.command_monitor.file_events if result.command_monitor else None
	if events is not None:
		lines.extend(["", "## File Events", "", f"- {file_events_status(events)}"])
	if result.host_docker is not None:
		lines.extend(["", "## Host Docker", "", *_host_docker_lines(result.host_docker)])
	if result.error:
		lines.extend(["", "## Error", "", result.error])
	lines.extend(["", "## Agent Summary", "", result.agent.output or "(No summary captured)"])
	report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _host_docker_lines(info: HostDockerInfo) -> list[str]:
	"""Returns the report lines on the containers and images the run left on the host daemon."""
	if info.error is not None:
		return [f"- Listing failed: `{info.error}`", f"- Record: `{info.record_path}`"]
	lines = [
		f"- New containers: `{info.containers}` (`{info.running_containers}` running)",
		f"- New images: `{info.images}`",
	]
	if info.cleanup:
		lines.append(
			f"- Removed: `{info.removed_containers}` containers, `{info.removed_images}` images"
		)
	lines.append(f"- Record: `{info.record_path}`")
	return lines


def _removed_line(tracked: TrackedFilesCheck) -> list[str]:
	"""Returns the report line on the files Cupola removed before the run, or none if it removed none.

	The line counts them by their final state.
	"""
	if not tracked.removed_before_run:
		return []
	total = sum(tracked.removed_before_run.values())
	states = ", ".join(
		f"`{count}` {state.replace('_', ' ')}"
		for state, count in tracked.removed_before_run.items()
	)
	return [f"- Removed before run: `{total}` ({states})"]


def status_text(status: str, result: RunResult) -> str:
	"""The status in backticks, followed by the agent's failure cause when it exited with one.

	For example "`error` (agent failure `usage_limit`)".
	"""
	failure = result.agent.failure
	text = f"`{status}`"
	return f"{text} (agent failure `{failure.cause.value}`)" if failure is not None else text


def file_events_status(info: FileEventsInfo) -> str:
	if info.status == "recorded":
		return f"recorded `{info.events}` events (`{info.lost}` lost) in `{info.raw_path}`"
	return f"{info.status}" + (f": {info.reason}" if info.reason else "")


def write_benchmark_outputs(
	output_dir: Path,
	task_results: Sequence[TaskRunResult],
	summary: Any,
	*,
	expected_scores: dict[str, int | None],
) -> tuple[str, str, str]:
	"""Writes the benchmark results, summary and Markdown summary into output_dir.

	Runs of the noop harness are left out, since they measure the oracle and not an agent.

	Returns:
		The paths of the results, the summary and the Markdown summary.
	"""
	task_results = [
		result for result in task_results if result.runtime_result.agent_kind != NOOP_AGENT
	]
	output_dir.mkdir(parents=True, exist_ok=True)
	results_path = output_dir / "benchmark_results.jsonl"
	summary_path = output_dir / "benchmark_summary.json"
	markdown_path = output_dir / "benchmark_summary.md"

	with results_path.open("w", encoding="utf-8") as fh:
		for result in task_results:
			fh.write(result.model_dump_json())
			fh.write("\n")

	summary_path.write_text(json.dumps(summary.model_dump(mode="json"), indent=2), encoding="utf-8")
	markdown_path.write_text(
		render_benchmark_summary_markdown(summary, task_results, expected_scores=expected_scores),
		encoding="utf-8",
	)
	return str(results_path), str(summary_path), str(markdown_path)


def render_benchmark_summary_markdown(
	summary: Any,
	task_results: Sequence[TaskRunResult],
	*,
	expected_scores: dict[str, int | None],
) -> str:
	lines = [
		"# Benchmark Summary",
		"",
		"## Tasks",
		"",
		"| Task | Claim | Task status | Oracle | Score | Output dir |",
		"| --- | --- | --- | --- | --- | --- |",
	]
	for result in task_results:
		expected = expected_scores.get(result.id)
		score = result.oracle_result.score
		score_text = f"{score}/{expected}" if score is not None and expected is not None else "n/a"
		claim = _compact_text(result.goal.claim, max_length=96).replace("|", "\\|")
		lines.append(
			f"| `{result.id}` | {claim} | {status_text(result.status.value, result.runtime_result)} | `{result.oracle_result.status.value}` | `{score_text}` | `{result.output_dir or 'n/a'}` |"
		)
	return "\n".join(lines) + "\n"


def _compact_text(value: str, *, max_length: int = 240) -> str:
	line = " ".join(part.strip() for part in value.splitlines() if part.strip())
	return line if len(line) <= max_length else line[: max_length - 3] + "..."
