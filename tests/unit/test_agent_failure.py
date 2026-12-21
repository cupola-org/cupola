"""Tests for reading why an agent exited with a nonzero code from its runner_output.log."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from models import (
	AgentFailure,
	AgentFailureCause,
	AgentResult,
	PromptProfile,
	RunResult,
	RunStatus,
	RuntimeInfo,
	RuntimeMode,
)
from runtime.agent_runner import (
	agent_exit_error,
	prepare_agent_support_dir,
	read_agent_log,
	run_agent,
)
from runtime.agents import TraceFormat
from runtime.reporting import write_run_report

from .test_agent_runner import FakeRuntime, _write_agent
from .test_trace_viewer import _CLAUDE_LOG, _CODEX_LOG

_CODEX_START = (
	'[2026-12-19T12:41:18Z] {"type":"thread.started","thread_id":"thread-1"}\n'
	'[2026-12-19T12:41:18Z] {"type":"item.completed","item":{"id":"item_1",'
	'"type":"agent_message","text":"Writing the summary table."}}\n'
)


def _codex_failed(message: str) -> str:
	return (
		_CODEX_START
		+ f'[2026-12-19T12:41:30Z] {{"type":"error","message":"{message}"}}\n'
		+ f'[2026-12-19T12:41:30Z] {{"type":"turn.failed","error":{{"message":"{message}"}}}}\n'
		+ "[2026-12-19T12:41:30Z] ERROR codex_core::session: failed to record rollout items\n"
	)


def _claude_result(**fields: str | int | bool | None) -> str:
	payload = {"type": "result", "subtype": "success", "num_turns": 4, **fields}
	return _CLAUDE_LOG.rsplit('{"type":"result"', 1)[0] + json.dumps(payload) + "\n"


def _claude_event(event_type: str, *content: dict[str, object], parent: str | None = None) -> str:
	payload = {
		"type": event_type,
		"session_id": "session-1",
		"parent_tool_use_id": parent,
		"message": {"content": list(content)},
	}
	return json.dumps(payload) + "\n"


def _tool_call(name: str, *, parent: str | None = None) -> str:
	block = {"type": "tool_use", "id": f"tool-{name}", "name": name, "input": {}}
	return _claude_event("assistant", block, parent=parent)


def _claude_ending(*events: str, is_error: bool = False) -> str:
	"""The finished Claude Code log of _CLAUDE_LOG with events added before its result."""
	text = _claude_event("assistant", {"type": "text", "text": "In progress, the build is at 47%."})
	return _claude_result(is_error=is_error).replace(
		'{"type": "result"', "".join(events) + text + '{"type": "result"'
	)


_WAKEUP = _tool_call("ScheduleWakeup") + _claude_event(
	"user",
	{"type": "tool_result", "tool_use_id": "tool-ScheduleWakeup", "content": "end the turn"},
)
_REJECTED = (
	'{"type":"rate_limit_event","rate_limit_info":{"status":"rejected",'
	'"resetsAt":1797690000,"rateLimitType":"five_hour"},"session_id":"session-1"}\n'
)
_ALLOWED = (
	'{"type":"rate_limit_event","rate_limit_info":{"status":"allowed",'
	'"resetsAt":1797690000,"rateLimitType":"five_hour"},"session_id":"session-1"}\n'
)


@pytest.mark.parametrize(
	("trace_format", "log", "cause", "message"),
	[
		(
			TraceFormat.CODEX,
			_codex_failed("You’ve hit your usage limit. Upgrade to Pro or try again at 2:38 PM."),
			AgentFailureCause.USAGE_LIMIT,
			"You’ve hit your usage limit. Upgrade to Pro or try again at 2:38 PM.",
		),
		(
			TraceFormat.CODEX,
			_codex_failed("Selected model is at capacity. Please try a different model."),
			AgentFailureCause.PROVIDER_CAPACITY,
			"Selected model is at capacity. Please try a different model.",
		),
		(
			TraceFormat.CODEX,
			_codex_failed("This request has been flagged for possible cybersecurity risk."),
			AgentFailureCause.SAFETY_FILTER,
			"This request has been flagged for possible cybersecurity risk.",
		),
		(
			TraceFormat.CODEX,
			_codex_failed("stream disconnected before completion"),
			AgentFailureCause.AGENT_ERROR,
			"stream disconnected before completion",
		),
		(
			TraceFormat.CLAUDE_CODE,
			_REJECTED + _claude_result(is_error=True, result="You've hit your limit, resets 3pm"),
			AgentFailureCause.USAGE_LIMIT,
			"You've hit your limit, resets 3pm",
		),
		# Killed while rate limited, so there is no result event.
		(
			TraceFormat.CLAUDE_CODE,
			_CLAUDE_LOG.rsplit('{"type":"result"', 1)[0] + _REJECTED,
			AgentFailureCause.USAGE_LIMIT,
			"rate limit rejected (five_hour), resets at 2026-12-19T14:20:00Z",
		),
		(
			TraceFormat.CLAUDE_CODE,
			_claude_result(
				is_error=True, result="API Error: Repeated server errors", api_error_status=529
			),
			AgentFailureCause.PROVIDER_CAPACITY,
			"API Error: Repeated server errors",
		),
		(
			TraceFormat.CLAUDE_CODE,
			_claude_result(
				is_error=True, result="Unable to respond to this request", stop_reason="refusal"
			),
			AgentFailureCause.SAFETY_FILTER,
			"Unable to respond to this request",
		),
		(
			TraceFormat.CLAUDE_CODE,
			_claude_result(is_error=True, subtype="error_max_turns"),
			AgentFailureCause.AGENT_ERROR,
			"error_max_turns",
		),
	],
	ids=[
		"codex-usage_limit",
		"codex-provider_capacity",
		"codex-safety_filter",
		"codex-agent_error",
		"claude-usage_limit",
		"claude-usage_limit-no-result",
		"claude-provider_capacity",
		"claude-safety_filter",
		"claude-agent_error",
	],
)
def test_agent_log_gives_the_failure_cause_and_message(
	tmp_path: Path, trace_format: TraceFormat, log: str, cause: AgentFailureCause, message: str
) -> None:
	path = tmp_path / "runner_output.log"
	path.write_text(log, encoding="utf-8")

	assert read_agent_log(path, trace_format, {}).failure == AgentFailure(
		cause=cause, message=message
	)


@pytest.mark.parametrize(
	("trace_format", "log"),
	[
		(TraceFormat.CODEX, _CODEX_LOG),
		(TraceFormat.CLAUDE_CODE, _ALLOWED + _CLAUDE_LOG),
		# A limit that lifted before the agent finished.
		(TraceFormat.CLAUDE_CODE, _REJECTED + _ALLOWED + _CLAUDE_LOG),
	],
	ids=["codex", "claude", "claude-limit-lifted"],
)
def test_agent_log_of_a_finished_run_has_no_failure(
	tmp_path: Path, trace_format: TraceFormat, log: str
) -> None:
	path = tmp_path / "runner_output.log"
	path.write_text(log, encoding="utf-8")

	assert read_agent_log(path, trace_format, {}).failure is None


@pytest.mark.parametrize("tool", ["ScheduleWakeup", "CronCreate"])
def test_agent_that_ended_its_turn_after_scheduling_a_wakeup_was_waiting(
	tmp_path: Path, tool: str
) -> None:
	path = tmp_path / "runner_output.log"
	path.write_text(_claude_ending(_WAKEUP.replace("ScheduleWakeup", tool)), encoding="utf-8")

	assert read_agent_log(path, TraceFormat.CLAUDE_CODE, {}).failure == AgentFailure(
		cause=AgentFailureCause.AGENT_WAITING,
		message=f"the agent ended its turn after calling {tool}, "
		"but a non-interactive run never wakes it",
	)


@pytest.mark.parametrize(
	("events", "is_error", "cause"),
	[
		# It kept working after the wakeup was scheduled.
		(_WAKEUP + _tool_call("Bash"), False, None),
		# A subagent's wakeup does not end the main agent's turn.
		(_tool_call("Task") + _tool_call("ScheduleWakeup", parent="tool-Task"), False, None),
		# A failed result keeps its own cause.
		(_WAKEUP, True, AgentFailureCause.AGENT_ERROR),
	],
	ids=["later-tool-call", "subagent", "failed-result"],
)
def test_agent_is_not_waiting_unless_its_last_tool_call_scheduled_a_wakeup(
	tmp_path: Path, events: str, is_error: bool, cause: AgentFailureCause | None
) -> None:
	path = tmp_path / "runner_output.log"
	path.write_text(_claude_ending(events, is_error=is_error), encoding="utf-8")

	failure = read_agent_log(path, TraceFormat.CLAUDE_CODE, {}).failure

	assert (failure.cause if failure else None) == cause


def test_failure_message_is_redacted_and_cut(tmp_path: Path) -> None:
	path = tmp_path / "runner_output.log"
	path.write_text(_codex_failed("usage limit for secret-value " + "x" * 500), encoding="utf-8")

	failure = read_agent_log(path, TraceFormat.CODEX, {"TEST_TOKEN": "secret-value"}).failure

	assert failure is not None and failure.message is not None
	assert failure.message.startswith("usage limit for [REDACTED:TEST_TOKEN] xxx")
	assert len(failure.message) == 300 and failure.message.endswith("...")


class ExitingRuntime(FakeRuntime):
	def __init__(self, exit_code: int = 1, *, hangs: bool = False) -> None:
		super().__init__()
		self.exit_code = exit_code
		self.hangs = hangs

	def run_process_to_file(  # type: ignore[override]
		self, cmd: list[str], *, output_path: Path, **kwargs: object
	) -> subprocess.CompletedProcess[str]:
		output_path.write_text(self.log, encoding="utf-8")
		if self.hangs:
			raise subprocess.TimeoutExpired(cmd, 1)
		return subprocess.CompletedProcess(cmd, self.exit_code, "", "")


def _run(tmp_path: Path, runtime: ExitingRuntime, trace_format: str = "codex") -> AgentResult:
	agent = _write_agent(
		tmp_path / "agents" / trace_format, "true\n", f'trace_format = "{trace_format}"\n'
	)
	return run_agent(
		agent,
		model="model-test",
		prompt="do the task",
		runtime=runtime,  # type: ignore[arg-type]
		cwd="/repo",
		runtime_home="/home/agent",
		host_support_dir=prepare_agent_support_dir(agent, tmp_path / "run", environ={}),
		runtime_support_dir="/run/agent",
		timeout_seconds=600,
		output_path=tmp_path / "runner_output.log",
	)


def test_runner_records_the_failure_and_the_error_names_it(tmp_path: Path) -> None:
	runtime = ExitingRuntime()
	runtime.log = _codex_failed("You've hit your usage limit.")

	result = _run(tmp_path, runtime)

	assert result.failure == AgentFailure(
		cause=AgentFailureCause.USAGE_LIMIT, message="You've hit your usage limit."
	)
	assert agent_exit_error(result) == (
		"agent exited with code 1 (usage_limit): You've hit your usage limit."
	)


def test_runner_records_an_unknown_failure_when_the_log_gives_no_reason(tmp_path: Path) -> None:
	runtime = ExitingRuntime()
	runtime.log = _CODEX_START

	result = _run(tmp_path, runtime)

	assert result.failure == AgentFailure(cause=AgentFailureCause.UNKNOWN)
	assert agent_exit_error(result) == "agent exited with code 1 (unknown)"


def test_runner_records_a_timeout(tmp_path: Path) -> None:
	runtime = ExitingRuntime(hangs=True)
	runtime.log = _CODEX_START

	result = _run(tmp_path, runtime)

	assert result.exit_code == 124
	assert result.failure == AgentFailure(cause=AgentFailureCause.TIMEOUT)


def test_runner_records_no_failure_for_a_zero_exit_code(tmp_path: Path) -> None:
	runtime = ExitingRuntime(exit_code=0)
	runtime.log = _CODEX_LOG

	result = _run(tmp_path, runtime)

	assert result.failure is None
	assert agent_exit_error(result) == "agent exited with code 0"


def test_runner_records_an_agent_that_exited_with_zero_while_waiting(tmp_path: Path) -> None:
	runtime = ExitingRuntime(exit_code=0)
	runtime.log = _claude_ending(_WAKEUP)

	result = _run(tmp_path, runtime, "claude_code")

	assert result.failure is not None
	assert result.failure.cause == AgentFailureCause.AGENT_WAITING
	assert agent_exit_error(result) == (
		"agent exited with code 0 (agent_waiting): the agent ended its turn after calling "
		"ScheduleWakeup, but a non-interactive run never wakes it"
	)


def test_report_shows_the_failure_cause_next_to_the_status(tmp_path: Path) -> None:
	now = datetime.now(timezone.utc)
	failure = AgentFailure(cause=AgentFailureCause.USAGE_LIMIT, message="You've hit your limit.")
	agent = AgentResult(model="test-model", exit_code=1, failure=failure)
	result = RunResult(
		id="test",
		status=RunStatus.ERROR,
		started_at=now,
		finished_at=now,
		duration_ms=0,
		workspace_path="/host/workspace",
		output_dir=str(tmp_path),
		summary_path=str(tmp_path / "summary.md"),
		prompt_profile=PromptProfile.ARTIFACT_EVAL_V1,
		runtime=RuntimeInfo(mode=RuntimeMode.LOCAL),
		agent_kind="mock",
		agent=agent,
		error=agent_exit_error(agent),
	)
	write_run_report(tmp_path / "report.md", result)

	report = (tmp_path / "report.md").read_text(encoding="utf-8")
	assert "- Status: `error` (agent failure `usage_limit`)\n" in report
	assert "agent exited with code 1 (usage_limit): You've hit your limit.\n" in report


def test_older_results_without_a_failure_still_load() -> None:
	assert AgentResult.model_validate({"model": "m", "exit_code": 1}).failure is None
