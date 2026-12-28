"""Tests that trajectory_stats counts the model replies and tool calls of each agent's trace."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import trajectory_stats  # noqa: E402


def log_line(ts, payload, day="2026-11-25"):
	return f"[{day}T{ts}Z] {json.dumps(payload)}"


def claude_block(ts, message_id, block):
	return log_line(ts, {"type": "assistant", "message": {"id": message_id, "content": [block]}})


def claude_result(ts, call_id):
	return log_line(
		ts,
		{
			"type": "user",
			"message": {
				"content": [{"type": "tool_result", "tool_use_id": call_id, "content": "ok"}]
			},
		},
	)


# One reply thinks and makes two calls together, the next reply answers.
CLAUDE = [
	claude_block("03:18:50", "msg_1", {"type": "thinking", "thinking": "Build and read."}),
	claude_block(
		"03:18:51",
		"msg_1",
		{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make"}},
	),
	claude_block(
		"03:18:51",
		"msg_1",
		{"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "README.md"}},
	),
	claude_result("03:18:52", "t2"),
	claude_result("03:19:30", "t1"),
	claude_block("03:19:35", "msg_2", {"type": "text", "text": "Built."}),
	log_line("03:19:36", {"type": "result", "subtype": "success", "num_turns": 5}),
]


def codex_item(ts, phase, item):
	return log_line(ts, {"type": f"item.{phase}", "item": item})


# The first command goes on in the background and logs its result after the model went on.
CODEX = [
	log_line("02:01:07", {"type": "thread.started", "thread_id": "abc"}),
	codex_item(
		"02:01:10", "completed", {"id": "i0", "type": "reasoning", "text": "**Start the run**"}
	),
	codex_item(
		"02:01:11", "started", {"id": "i1", "type": "command_execution", "command": "./run.sh"}
	),
	codex_item(
		"02:01:20", "completed", {"id": "i2", "type": "reasoning", "text": "**Check the log**"}
	),
	codex_item(
		"02:01:21", "started", {"id": "i3", "type": "command_execution", "command": "tail run.log"}
	),
	codex_item(
		"02:01:22",
		"completed",
		{"id": "i3", "type": "command_execution", "command": "tail run.log", "exit_code": 0},
	),
	codex_item(
		"02:05:00",
		"completed",
		{"id": "i1", "type": "command_execution", "command": "./run.sh", "exit_code": 0},
	),
	codex_item("02:05:01", "completed", {"id": "i4", "type": "agent_message", "text": "Done."}),
]

# Status events number the model's requests. The first request makes two calls.
DSH = [
	log_line("08:15:30", {"type": "session", "sessionId": "s1"}),
	log_line("08:15:30", {"type": "status", "phase": "step_start", "turn": 1, "step": 1}),
	log_line("08:15:31", {"type": "thinking", "text": "Look around."}),
	log_line(
		"08:15:31",
		{"type": "tool_call", "callId": "c1", "tool": "bash", "input": {"command": "ls"}},
	),
	log_line(
		"08:15:31",
		{"type": "tool_call", "callId": "c2", "tool": "write", "input": {"path": "a.txt"}},
	),
	log_line(
		"08:15:32", {"type": "tool_result", "callId": "c1", "status": "completed", "result": "a"}
	),
	log_line(
		"08:15:32", {"type": "tool_result", "callId": "c2", "status": "completed", "result": "ok"}
	),
	log_line("08:15:33", {"type": "status", "phase": "step_start", "turn": 1, "step": 2}),
	log_line(
		"08:15:34",
		{"type": "tool_call", "callId": "c3", "tool": "bash", "input": {"command": "cat a.txt"}},
	),
	log_line(
		"08:15:35", {"type": "tool_result", "callId": "c3", "status": "completed", "result": "a"}
	),
	log_line("08:15:36", {"type": "final", "text": "Done."}),
]


def zcode(ts, kind, payload):
	return log_line(
		ts,
		{"type": kind, "timestamp": f"2026-11-25T{ts}.000Z", "payload": payload},
		day="2026-11-25",
	)


ZCODE = [
	zcode(
		"10:27:52",
		"model.streaming",
		{"kind": "text_delta", "delta": "Reading.", "assistantMessageId": "m1"},
	),
	zcode(
		"10:27:53",
		"model.streaming",
		{"kind": "tool_call", "toolCallId": "z1", "toolName": "Read", "assistantMessageId": "m1"},
	),
	zcode(
		"10:27:54",
		"tool.updated",
		{"kind": "result", "toolCallId": "z1", "result": {"content": "text"}},
	),
	zcode(
		"10:27:55",
		"model.streaming",
		{"kind": "tool_call", "toolCallId": "z2", "toolName": "Bash", "assistantMessageId": "m2"},
	),
	zcode(
		"10:27:56",
		"tool.updated",
		{"kind": "result", "toolCallId": "z2", "result": {"content": "ok"}},
	),
	log_line("10:27:57", {"type": "result", "response": "Done."}),
]


@pytest.fixture
def run_dir(tmp_path):
	def write(lines):
		run = tmp_path / "asplos25_golf" / "claude" / "1" / "run"
		run.mkdir(parents=True)
		(run / trajectory_stats.RUNNER_LOG).write_text("\n".join(lines) + "\n", encoding="utf-8")
		return run

	return write


@pytest.mark.parametrize(
	("lines", "agent", "replies", "counted_by", "calls"),
	[
		(CLAUDE, "claude", 2, "reply ids", 2),
		(CODEX, "codex", 3, "step order", 2),
		(DSH, "deepseek", 2, "reply ids", 3),
		(ZCODE, "zcode", 2, "reply ids", 2),
	],
)
def test_model_replies_and_tool_calls_are_counted_from_the_steps(
	run_dir, lines, agent, replies, counted_by, calls
):
	row = trajectory_stats.run_stats(run_dir(lines))
	assert (row["agent"], row["model_replies"], row["replies_counted_by"], row["tool_calls"]) == (
		agent,
		replies,
		counted_by,
		calls,
	)


def test_each_agent_s_tool_names_belong_to_one_tool_type(run_dir):
	assert [
		trajectory_stats.tool_type(name)
		for name in ("Bash", "shell", "bash", "Read", "TodoWrite", "TaskOutput", "Mystery")
	] == ["shell", "shell", "shell", "read", "plan", "background", "other"]
	row = trajectory_stats.run_stats(run_dir(DSH))
	assert (row["calls_shell"], row["calls_edit"], row["calls_other"]) == (2, 1, 0)
	assert row["tools_by_name"] == {"bash": 2, "write": 1}


def test_the_csv_has_one_row_per_run_and_takes_the_directory_above_run(run_dir, capsys):
	run = run_dir(CLAUDE)
	trajectory_stats.main([str(run.parent)])
	lines = capsys.readouterr().out.splitlines()
	assert lines[0] == (
		"task,agent,run,model_replies,replies_counted_by,tool_calls,calls_shell,calls_read,calls_edit,"
		"calls_search,calls_web,calls_plan,calls_background,calls_subagent,calls_other,tools_by_name"
	)
	assert lines[1:] == ["asplos25_golf,claude,1,2,reply ids,2,1,1,0,0,0,0,0,0,0,Bash:1;Read:1"]


def test_the_task_comes_from_the_run_s_records_before_its_path(run_dir):
	run = run_dir(CLAUDE)
	(run / "result.jsonl").write_text(json.dumps({"id": "eurosys25_wali"}) + "\n", encoding="utf-8")
	assert trajectory_stats.run_stats(run)["task"] == "eurosys25_wali"


def test_no_cell_holds_a_comma_when_the_run_path_has_one(tmp_path, capsys):
	run = tmp_path / "a,b" / "run"
	run.mkdir(parents=True)
	(run / trajectory_stats.RUNNER_LOG).write_text("\n".join(CLAUDE) + "\n", encoding="utf-8")
	trajectory_stats.main([str(run)])
	header, row = capsys.readouterr().out.splitlines()
	assert len(row.split(",")) == len(header.split(","))
	assert row.split(",")[2] == "a;b"


def test_a_directory_without_a_trace_is_a_one_line_error(tmp_path):
	with pytest.raises(SystemExit, match="no runner_output.log"):
		trajectory_stats.main([str(tmp_path)])
