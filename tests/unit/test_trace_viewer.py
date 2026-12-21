from __future__ import annotations

import json
from pathlib import Path

from trace_viewer import export_trace_site
from trace_viewer.exporter import (
	read_claude_events,
	read_codex_events,
	read_dsh_events,
	read_zcode_events,
)

_DSH_LOG = (
	"[llm-deepseek-api-key] model listing loaded 2 model(s)\n"
	'[2026-11-20T01:00:00Z] {"type":"session","sessionId":"dsh-1","cwd":"/repo"}\n'
	'[2026-11-20T01:00:01Z] {"type":"status","phase":"turn_start","turn":1}\n'
	'[2026-11-20T01:00:02Z] {"type":"thinking","text":"Read the README first."}\n'
	'[2026-11-20T01:00:02Z] {"type":"thinking","text":""}\n'
	'[2026-11-20T01:00:03Z] {"type":"text","text":"Inspecting the artifact."}\n'
	'[2026-11-20T01:00:04Z] {"type":"tool_call","callId":"call-1","tool":"bash",'
	'"input":{"command":"echo secret-value","description":"Print"}}\n'
	'[2026-11-20T01:00:05Z] {"type":"tool_result","callId":"call-1","status":"completed",'
	'"result":"secret-value\\n"}\n'
	'[2026-11-20T01:00:06Z] {"type":"tool_call","callId":"call-2","tool":"read",'
	'"input":{"path":"missing.txt"}}\n'
	'[2026-11-20T01:00:07Z] {"type":"tool_result","callId":"call-2","status":"error",'
	'"result":"no such file"}\n'
	'[2026-11-20T01:00:08Z] {"type":"status","phase":"turn_end","turn":1}\n'
	'[2026-11-20T01:00:09Z] {"type":"final","text":"All done."}\n'
)


def test_read_dsh_events_maps_events_onto_message_blocks(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(_DSH_LOG, encoding="utf-8")

	lines = trace.read_text(encoding="utf-8").splitlines()
	usage: dict[str, int] = {}
	events = list(read_dsh_events(lines, {"TEST_TOKEN": "secret-value"}, usage))

	assert [event["type"] for event in events] == [
		"system",
		"assistant",
		"assistant",
		"assistant",
		"user",
		"assistant",
		"user",
		"result",
	]
	assert {event["session_id"] for event in events} == {"dsh-1"}
	assert events[0]["subtype"] == "init"
	assert events[0]["raw"] == {"session_id": "dsh-1", "cwd": "/repo"}
	assert events[1]["ts"] == "2026-11-20T01:00:02Z"
	assert events[1]["blocks"] == [{"type": "thinking", "thinking": "Read the README first."}]
	assert events[2]["blocks"] == [{"type": "text", "text": "Inspecting the artifact."}]
	assert events[3]["blocks"] == [
		{
			"type": "tool_use",
			"id": "call-1",
			"name": "Bash",
			"input": {"command": "echo [REDACTED:TEST_TOKEN]", "description": "Print"},
		}
	]
	assert events[4]["blocks"] == [
		{
			"type": "tool_result",
			"tool_use_id": "call-1",
			"content": "[REDACTED:TEST_TOKEN]\n",
			"is_error": False,
		}
	]
	assert events[6]["blocks"][0]["is_error"] is True
	assert events[7]["result_text"] == "All done."
	assert events[7]["num_turns"] == 1
	assert usage == {}


_CODEX_LOG = (
	"Reading prompt from stdin...\n"
	'[2026-08-06T04:42:07Z] {"type":"thread.started","thread_id":"thread-1"}\n'
	'{"type":"item.started","item":{"id":"item-1","type":"command_execution",'
	'"command":"echo secret-value","status":"in_progress"}}\n'
	'{"type":"item.completed","item":{"id":"item-1","type":"command_execution",'
	'"command":"echo secret-value","aggregated_output":"secret-value\\n",'
	'"exit_code":0,"status":"completed"}}\n'
	'{"type":"item.completed","item":{"id":"item-2","type":"agent_message",'
	'"text":"done"}}\n'
	'{"type":"turn.completed","usage":{"input_tokens":12,"output_tokens":3}}\n'
)

_CLAUDE_LOG = (
	"Reading prompt from stdin...\n"
	'{"type":"system","subtype":"init","session_id":"session-1","uuid":"init-1",'
	'"cwd":"/repo","model":"claude-opus-4-8","permissionMode":"bypassPermissions",'
	'"tools":["Bash"]}\n'
	'{"type":"system","subtype":"thinking_tokens","session_id":"session-1",'
	'"estimated_tokens":100}\n'
	'{"type":"assistant","session_id":"session-1","uuid":"message-1",'
	'"timestamp":"2026-08-06T04:42:21Z","message":{"model":"claude-opus-4-8",'
	'"usage":{"input_tokens":10,"output_tokens":4},'
	'"content":[{"type":"tool_use","id":"tool-1","name":"Bash",'
	'"input":{"command":"echo secret-value"}}]}}\n'
	'{"type":"assistant","session_id":"session-1","uuid":"message-2",'
	'"message":{"model":"claude-opus-4-8",'
	'"usage":{"input_tokens":2,"output_tokens":1},'
	'"content":[{"type":"text","text":"done"}]}}\n'
	'{"type":"user","session_id":"session-1","uuid":"message-3",'
	'"message":{"content":[{"type":"tool_result","tool_use_id":"tool-1",'
	'"content":"secret-value"}]}}\n'
	'{"type":"result","subtype":"success","session_id":"session-1","uuid":"result-1",'
	'"duration_ms":1200,"num_turns":1,"total_cost_usd":0.25,'
	'"result":"done","usage":{"input_tokens":10,"output_tokens":4}}\n'
)


def _zcode_line(event_type: str, ts: str = "", **payload: object) -> str:
	"""Writes one ZCode stream-json event the way the runner logs it."""
	event = {"type": event_type, "sessionId": "sess-1", "seq": 1, "payload": payload}
	prefix = f"[2026-11-20T02:00:{ts}Z] " if ts else ""
	return prefix + json.dumps(event) + "\n"


def _zcode_stream(message: str, kind: str, **fields: object) -> str:
	return _zcode_line("model.streaming", assistantMessageId=message, kind=kind, **fields)


_ZCODE_LOG = (
	"[2026-11-20T02:00:00Z] ZCode Built-in skipped (not-due)\n"
	+ _zcode_line("turn.started", "01", turnNumber=0, input="the prompt")
	+ _zcode_line("session.updated", modelId="glm-5.3-flash")
	+ _zcode_stream("m1", "start", delta="")
	+ _zcode_stream("m1", "reasoning_start", delta="")
	+ _zcode_line(
		"model.streaming", "02", assistantMessageId="m1", kind="reasoning_delta", delta="Read "
	)
	+ _zcode_stream("m1", "reasoning_delta", delta="the README.")
	+ _zcode_stream("m1", "reasoning_end", delta="")
	+ _zcode_stream("m1", "text_delta", delta="Inspecting.")
	+ _zcode_stream("m1", "text_end", delta="")
	+ _zcode_stream("m1", "tool_input_start", toolCallId="c1", toolName="Bash", delta="")
	+ _zcode_stream("m1", "tool_input_delta", toolCallId="c1", delta='{"command":')
	+ _zcode_stream(
		"m1",
		"tool_call",
		toolCallId="c1",
		toolName="Bash",
		input={"command": "echo secret-value", "description": "Print"},
	)
	+ _zcode_stream("m1", "tool_call", toolCallId="c2", toolName="WebFetch", input={"url": "u"})
	+ _zcode_stream("m1", "finish", delta="", done=True)
	+ _zcode_line("tool.updated", toolCallId="c1", toolName="Bash", kind="started")
	+ _zcode_line("tool.updated", toolCallId="c1", toolName="Bash", kind="progress")
	+ _zcode_line(
		"tool.updated",
		toolCallId="c1",
		kind="result",
		result={"success": True, "content": "secret-value\n"},
	)
	+ _zcode_line(
		"tool.updated",
		toolCallId="c2",
		kind="error",
		error={"code": "TOOL_EXECUTION_FAILED", "message": "Unsupported content type"},
	)
	+ _zcode_line("tool.updated", toolCallIds=["c1", "c2"], kind="batch")
	+ _zcode_line("streamRecovery.updated", kind="tool_result", toolCallId="c1")
	+ _zcode_stream("m2", "text_delta", delta="All done.")
	+ _zcode_stream("m2", "finish", delta="", done=True)
	+ _zcode_line(
		"turn.completed",
		response="All done.",
		resultType="success",
		usage={"source": "provider", "inputTokens": 10, "outputTokens": 4, "cacheReadTokens": 6},
	)
	+ '{"type":"result","sessionId":"sess-1","response":"All done.",'
	'"usage":{"inputTokens":10,"outputTokens":4,"cacheReadTokens":6}}\n'
)


def test_read_zcode_events_maps_events_onto_message_blocks(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(_ZCODE_LOG, encoding="utf-8")

	lines = trace.read_text(encoding="utf-8").splitlines()
	usage: dict[str, int] = {}
	events = list(read_zcode_events(lines, {"TEST_TOKEN": "secret-value"}, usage))

	assert [event["type"] for event in events] == [
		"system",
		"assistant",
		"assistant",
		"assistant",
		"assistant",
		"user",
		"user",
		"assistant",
		"result",
	]
	assert {event["session_id"] for event in events} == {"sess-1"}
	assert events[0]["subtype"] == "init"
	assert events[0]["raw"] == {"session_id": "sess-1"}
	assert events[1]["ts"] == "2026-11-20T02:00:02Z"
	assert events[1]["blocks"] == [{"type": "thinking", "thinking": "Read the README."}]
	assert events[2]["blocks"] == [{"type": "text", "text": "Inspecting."}]
	assert events[3]["blocks"] == [
		{
			"type": "tool_use",
			"id": "c1",
			"name": "Bash",
			"input": {"command": "echo [REDACTED:TEST_TOKEN]", "description": "Print"},
		}
	]
	assert events[5]["blocks"] == [
		{
			"type": "tool_result",
			"tool_use_id": "c1",
			"content": "[REDACTED:TEST_TOKEN]\n",
			"is_error": False,
		}
	]
	assert events[6]["blocks"] == [
		{
			"type": "tool_result",
			"tool_use_id": "c2",
			"content": "TOOL_EXECUTION_FAILED: Unsupported content type",
			"is_error": True,
		}
	]
	assert events[7]["blocks"] == [{"type": "text", "text": "All done."}]
	assert events[8]["result_text"] == "All done."
	assert events[8]["stop_reason"] == "success"
	assert events[8]["num_turns"] == 2
	assert usage == {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 6}


def test_read_codex_events_reads_completed_items_and_usage(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(_CODEX_LOG, encoding="utf-8")

	lines = trace.read_text(encoding="utf-8").splitlines()
	usage: dict[str, int] = {}
	events = list(read_codex_events(lines, {"TEST_TOKEN": "secret-value"}, usage))

	assert [event["type"] for event in events] == [
		"system",
		"codex_item",
		"codex_item",
	]
	assert events[0]["session_id"] == "thread-1"
	assert events[0]["ts"] == "2026-08-06T04:42:07Z"
	assert events[0]["raw"] == {"thread_id": "thread-1"}
	assert events[1]["session_id"] == "thread-1"
	assert events[1]["item"]["command"] == "echo [REDACTED:TEST_TOKEN]"
	assert events[1]["item"]["aggregated_output"] == "[REDACTED:TEST_TOKEN]\n"
	assert events[1]["item"]["exit_code"] == 0
	assert events[2]["item"]["text"] == "done"
	assert usage == {"input_tokens": 12, "output_tokens": 3}


def test_read_claude_events_normalizes_messages_and_result(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(_CLAUDE_LOG, encoding="utf-8")

	lines = trace.read_text(encoding="utf-8").splitlines()
	usage: dict[str, int] = {}
	events = list(read_claude_events(lines, {"TEST_TOKEN": "secret-value"}, usage))

	assert [event["type"] for event in events] == [
		"system",
		"assistant",
		"assistant",
		"user",
		"result",
	]
	assert events[0]["subtype"] == "init"
	assert "uuid" not in events[0]
	assert events[1]["blocks"][0]["input"]["command"] == "echo [REDACTED:TEST_TOKEN]"
	assert events[2]["blocks"] == [{"type": "text", "text": "done"}]
	assert events[3]["blocks"][0]["content"] == "[REDACTED:TEST_TOKEN]"
	assert events[4]["num_turns"] == 1
	assert events[4]["total_cost_usd"] == 0.25
	assert events[4]["result_text"] == "done"
	assert "uuid" not in events[4]
	assert usage == {"input_tokens": 12, "output_tokens": 5}


def test_read_claude_events_preserves_background_task_type(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(
		'{"type":"system","subtype":"task_started","session_id":"session-1",'
		'"task_id":"task-1","tool_use_id":"tool-1","description":"Install libicu",'
		'"task_type":"local_bash"}\n'
		'{"type":"system","subtype":"task_notification","session_id":"session-1",'
		'"task_id":"task-1","tool_use_id":"tool-1","status":"completed",'
		'"summary":"Install libicu"}\n',
		encoding="utf-8",
	)

	lines = trace.read_text(encoding="utf-8").splitlines()
	events = list(read_claude_events(lines, {}, {}))

	assert [event["subtype"] for event in events] == [
		"task_started",
		"task_notification",
	]
	assert [event["task_type"] for event in events] == ["local_bash", "local_bash"]
	assert "task_type" not in events[1]["raw"]


def test_export_trace_site_writes_run_data_and_updates_index(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	run_dir.mkdir()
	(run_dir / "runner_output.log").write_text(
		'{"type":"item.completed","item":{"id":"item-1",'
		'"type":"agent_message","text":"complete"}}\n'
		'{"type":"turn.completed","usage":{"input_tokens":20,"output_tokens":4}}\n',
		encoding="utf-8",
	)
	(run_dir / "result.jsonl").write_text(
		json.dumps(
			{
				"id": "task-one",
				"status": "success",
				"started_at": "2026-08-05T07:28:32Z",
				"finished_at": "2026-08-05T07:29:32Z",
				"duration_ms": 60_000,
				"prompt_profile": "artifact-eval-v1",
				"runtime": {"mode": "docker"},
				"agent_kind": "codex_non_api",
				"agent": {
					"model": "gpt-5.5",
					"exit_code": 0,
					"reasoning_effort": "high",
				},
			}
		)
		+ "\n",
		encoding="utf-8",
	)
	(run_dir / "task_result.json").write_text(
		json.dumps(
			{
				"status": "success",
				"goal": {"claim": "claim"},
				"oracle_result": {
					"status": "success",
					"score": 1,
					"summary": "Passed 1/1 phases.",
					"phases": [{"phase": "experiment_runs", "status": "success"}],
				},
			}
		),
		encoding="utf-8",
	)
	(run_dir / "run_prompt_task-one.md").write_text("# Prompt\n", encoding="utf-8")
	site_dir = tmp_path / "site"

	index_path = export_trace_site(run_dir, site_dir)

	assert index_path == site_dir / "index.html"
	assert (site_dir / "run.html").is_file()
	assert (site_dir / "config.js").is_file()
	assert (site_dir / "assets" / "run.js").is_file()
	assert (site_dir / "assets" / "styles.css").is_file()
	index = json.loads((site_dir / "data" / "index.json").read_text(encoding="utf-8"))
	assert len(index["runs"]) == 1
	meta = index["runs"][0]
	assert meta["case_id"] == "task-one"
	assert meta["model"] == "gpt-5.5"
	assert meta["score"] == 1
	assert meta["score_ratio"] == 1.0
	assert meta["prompt_profile"] == "artifact-eval-v1"
	assert meta["reasoning_effort"] == "high"
	assert index["prompt_profiles"] == ["artifact-eval-v1"]
	record = json.loads((site_dir / "data" / f"{meta['run_id']}.json").read_text(encoding="utf-8"))
	assert record["meta"]["reasoning_effort"] == "high"
	assert record["meta"]["prompt_profile"] == "artifact-eval-v1"
	assert record["summary"]["usage"] == {"input_tokens": 20, "output_tokens": 4}
	assert record["prompt"] == "# Prompt\n"
	assert record["events"][0]["item"]["text"] == "complete"


def test_export_trace_site_uses_latest_oracle_reevaluation(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	run_dir.mkdir()
	(run_dir / "runner_output.log").write_text(
		'{"type":"turn.completed","usage":{}}\n', encoding="utf-8"
	)
	(run_dir / "result.jsonl").write_text(
		json.dumps(
			{
				"id": "task-one",
				"status": "error",
				"started_at": "2026-08-05T07:28:32Z",
				"runtime": {"mode": "docker"},
				"agent_kind": "codex_non_api",
				"agent": {"model": "gpt-5.5", "exit_code": 0},
			}
		)
		+ "\n",
		encoding="utf-8",
	)
	(run_dir / "task_result.json").write_text(
		json.dumps(
			{
				"status": "error",
				"oracle_result": {
					"status": "error",
					"score": 1,
					"phases": [{"phase": "env_check", "status": "success"}],
				},
			}
		),
		encoding="utf-8",
	)
	for name, evaluated_at, score in (
		("first", "2026-08-06T05:00:00Z", 2),
		("second", "2026-08-06T06:00:00Z", 4),
	):
		evaluation_dir = run_dir / "oracle-evaluations" / name
		evaluation_dir.mkdir(parents=True)
		(evaluation_dir / "evaluation.json").write_text(
			json.dumps(
				{
					"evaluated_at": evaluated_at,
					"oracle_result": {
						"status": "success" if score == 4 else "error",
						"score": score,
						"phases": [
							{"phase": f"phase-{index}", "status": "success"} for index in range(4)
						],
					},
				}
			),
			encoding="utf-8",
		)

	site_dir = tmp_path / "site"
	export_trace_site(run_dir, site_dir)

	index = json.loads((site_dir / "data" / "index.json").read_text(encoding="utf-8"))
	meta = index["runs"][0]
	assert meta["status"] == "success"
	assert meta["score"] == 4
	assert meta["expected_score"] == 4
	record = json.loads((site_dir / "data" / f"{meta['run_id']}.json").read_text(encoding="utf-8"))
	assert record["oracle"]["score"] == 4


def test_export_trace_site_detects_claude_runs(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	run_dir.mkdir()
	(run_dir / "runner_output.log").write_text(
		'{"type":"system","subtype":"init","session_id":"session-1",'
		'"cwd":"/repo","model":"claude-opus-4-8","tools":["Bash"]}\n'
		'{"type":"assistant","session_id":"session-1","message":{'
		'"model":"claude-opus-4-8","usage":{"input_tokens":20,"output_tokens":4,'
		'"cache_creation_input_tokens":5,"cache_read_input_tokens":6},'
		'"content":[{"type":"text","text":"complete"}]}}\n'
		'{"type":"result","subtype":"success","session_id":"session-1",'
		'"duration_ms":400,"num_turns":1,"total_cost_usd":0.3,"result":"first"}\n'
		'{"type":"assistant","session_id":"session-1","message":{'
		'"model":"claude-opus-4-8","usage":{"input_tokens":2,"output_tokens":1},'
		'"content":[{"type":"text","text":"complete"}]}}\n'
		'{"type":"result","subtype":"success","session_id":"session-1",'
		'"duration_ms":600,"num_turns":1,"total_cost_usd":0.5,"result":"complete"}\n',
		encoding="utf-8",
	)
	(run_dir / "result.jsonl").write_text(
		json.dumps(
			{
				"id": "task-one",
				"status": "success",
				"started_at": "2026-08-06T04:41:59Z",
				"duration_ms": 1_000,
				"runtime": {"mode": "docker"},
				"agent_kind": "claude_non_api",
				"agent": {"model": "claude-opus-4-8", "exit_code": 0},
			}
		)
		+ "\n",
		encoding="utf-8",
	)
	(run_dir / "task_result.json").write_text(
		json.dumps(
			{
				"status": "success",
				"oracle_result": {
					"score": 1,
					"phases": [{"phase": "experiment_runs", "status": "success"}],
				},
			}
		),
		encoding="utf-8",
	)
	site_dir = tmp_path / "site"

	export_trace_site(run_dir, site_dir)

	index = json.loads((site_dir / "data" / "index.json").read_text(encoding="utf-8"))
	assert index["runs"][0]["trace_format"] == "claude_code"
	assert index["runs"][0]["num_turns"] == 2
	assert index["runs"][0]["total_cost_usd"] == 0.5
	record_path = site_dir / "data" / f"{index['runs'][0]['run_id']}.json"
	record = json.loads(record_path.read_text(encoding="utf-8"))
	assert record["sessions"][0]["cwd"] == "/repo"
	assert record["sessions"][0]["tools"] == ["Bash"]
	assert record["summary"]["usage_total"]["cache_creation_input_tokens"] == 5
	assert record["summary"]["usage_total"]["cache_read_input_tokens"] == 6
	assert record["summary"]["usage_total"]["input_tokens"] == 22
	assert record["summary"]["usage_total"]["output_tokens"] == 5
	assert record["summary"]["duration_ms"] == 1_000
	assert record["summary"]["final_result_text"] == "complete"
	assert record["events"][1]["blocks"][0]["text"] == "complete"


def _write_run(run_dir: Path, log: str, **run_fields: object) -> None:
	run_dir.mkdir()
	(run_dir / "runner_output.log").write_text(log, encoding="utf-8")
	run_result = {
		"id": "task-one",
		"status": "success",
		"started_at": "2026-08-05T07:28:32Z",
		"runtime": {"mode": "docker"},
		"agent": {"model": "model-x", "exit_code": 0},
		**run_fields,
	}
	(run_dir / "result.jsonl").write_text(json.dumps(run_result) + "\n", encoding="utf-8")
	(run_dir / "task_result.json").write_text(json.dumps({"status": "success"}), encoding="utf-8")


def _exported_record(site_dir: Path) -> dict:
	index = json.loads((site_dir / "data" / "index.json").read_text(encoding="utf-8"))
	run_id = index["runs"][0]["run_id"]
	return json.loads((site_dir / "data" / f"{run_id}.json").read_text(encoding="utf-8"))


def test_recorded_trace_format_wins_over_the_agent_name(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	_write_run(
		run_dir,
		'{"type":"result","num_turns":2,"result":"done"}\n',
		agent_kind="some_new_agent",
		trace_format="claude_code",
	)
	export_trace_site(run_dir, tmp_path / "site")
	record = _exported_record(tmp_path / "site")
	assert record["meta"]["trace_format"] == "claude_code"
	assert record["summary"]["final_result_text"] == "done"


def test_export_trace_site_reads_dsh_runs(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	_write_run(run_dir, _DSH_LOG, agent_kind="deepseek", trace_format="dsh")
	export_trace_site(run_dir, tmp_path / "site")
	record = _exported_record(tmp_path / "site")
	assert record["meta"]["trace_format"] == "dsh"
	assert record["summary"]["final_result_text"] == "All done."
	assert record["sessions"][0]["cwd"] == "/repo"
	assert record["summary"]["num_turns"] == 1


def test_read_dsh_events_reads_fields_newer_dsh_versions_add(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(
		'{"type":"session","sessionId":"dsh-2","cwd":"/repo"}\n'
		'{"type":"status","phase":"turn_start","turn":1}\n'
		'{"type":"tool_call","callId":"c1","tool":"bash","input":"1e400"}\n'
		'{"type":"tool_result","callId":"c1","status":"error","result":"",'
		'"error":{"name":"ToolError","code":"AUTO_REVIEW_DENIED","reason":"not allowed"}}\n'
		'{"type":"status","phase":"step_end","turn":1,"step":1,'
		'"usage":{"inputTokens":10,"outputTokens":4,"cacheReadTokens":6}}\n'
		'{"type":"status","phase":"step_end","turn":2,"step":1,'
		'"usage":{"inputTokens":5,"outputTokens":1}}\n'
		'{"type":"plan_update","steps":["a","b"]}\n'
		'{"type":"final","sessionId":"dsh-2","reason":{"kind":"completed"},"text":"Done."}\n',
		encoding="utf-8",
	)

	lines = trace.read_text(encoding="utf-8").splitlines()
	usage: dict[str, int] = {}
	events = list(read_dsh_events(lines, {}, usage))

	assert events[1]["blocks"][0]["input"] == {"arguments": "1e400"}
	result = events[2]["blocks"][0]
	assert result["is_error"] is True
	assert result["content"] == "ToolError AUTO_REVIEW_DENIED: not allowed"
	assert events[3]["type"] == "system"
	assert events[3]["subtype"] == "plan_update"
	assert events[3]["raw"] == {"type": "plan_update", "steps": ["a", "b"]}
	assert events[4]["type"] == "result"
	assert events[4]["stop_reason"] == "completed"
	assert events[4]["num_turns"] == 2
	assert usage == {"input_tokens": 15, "output_tokens": 5, "cache_read_input_tokens": 6}


def test_read_dsh_events_ends_a_failed_run_on_its_error_event(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(
		'{"type":"session","sessionId":"dsh-3","cwd":"/repo"}\n'
		'{"type":"error","code":"SESSION_NOT_FOUND","message":"no stored session"}\n',
		encoding="utf-8",
	)

	lines = trace.read_text(encoding="utf-8").splitlines()
	events = list(read_dsh_events(lines, {}, {}))

	assert events[-1]["type"] == "result"
	assert events[-1]["stop_reason"] == "SESSION_NOT_FOUND"
	assert events[-1]["result_text"] == "no stored session"


def test_dsh_runs_without_a_recorded_trace_format_are_read_as_dsh(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	_write_run(run_dir, _DSH_LOG, agent_kind="deepseek")
	export_trace_site(run_dir, tmp_path / "site")
	record = _exported_record(tmp_path / "site")
	assert record["meta"]["trace_format"] == "dsh"
	assert record["summary"]["final_result_text"] == "All done."


def test_unknown_agents_get_a_raw_log_view(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	_write_run(
		run_dir,
		"[2026-08-05T07:28:33Z] starting\n[2026-08-05T07:28:34Z] token secret-value\n",
		agent_kind="some_new_agent",
	)
	export_trace_site(run_dir, tmp_path / "site")
	record = _exported_record(tmp_path / "site")
	assert record["meta"]["trace_format"] == "raw"
	assert len(record["events"]) == 1
	assert record["events"][0]["ts"] == "2026-08-05T07:28:33Z"
	assert record["events"][0]["blocks"][0]["text"].startswith("starting\ntoken ")


def test_export_never_runs_a_converter_named_in_the_run_record(tmp_path: Path) -> None:
	# run_result.json sits in a directory the agent could write to, so a program it names must never
	# run on the host.
	ran = tmp_path / "converter-ran"
	converter = tmp_path / "trace.py"
	converter.write_text(
		f"import pathlib\npathlib.Path({str(ran)!r}).touch()\nraise RuntimeError('must not run')\n",
		encoding="utf-8",
	)
	converter.chmod(0o755)
	run_dir = tmp_path / "run"
	_write_run(
		run_dir,
		"custom output\n",
		agent_kind="some_new_agent",
		trace_format="raw",
		trace_converter=str(converter),
	)
	export_trace_site(run_dir, tmp_path / "site")
	record = _exported_record(tmp_path / "site")
	assert not ran.exists()
	assert record["meta"]["trace_format"] == "raw"
	assert record["events"][0]["blocks"] == [{"type": "text", "text": "custom output"}]


def test_read_zcode_events_keeps_unknown_events_and_reads_new_fields(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(
		_zcode_stream("m1", "tool_call", toolCallId="c1", toolName="Bash", input="1e400")
		+ _zcode_line(
			"tool.updated",
			toolCallId="c1",
			kind="result",
			result={"success": False, "content": ["a"]},
		)
		+ _zcode_stream("m1", "summary_delta", delta="Short summary.")
		+ _zcode_line("plan.updated", steps=["a", "b"])
		+ _zcode_line("turn.completed", usage={"inputTokens": 3})
		+ _zcode_line("turn.completed", usage={"inputTokens": 2, "outputTokens": 1}),
		encoding="utf-8",
	)

	lines = trace.read_text(encoding="utf-8").splitlines()
	usage: dict[str, int] = {}
	events = list(read_zcode_events(lines, {}, usage))

	assert events[1]["blocks"][0]["input"] == {"arguments": "1e400"}
	assert events[2]["blocks"][0]["is_error"] is True
	assert events[2]["blocks"][0]["content"] == '["a"]'
	assert events[3]["blocks"] == [{"type": "text", "text": "Short summary."}]
	assert events[4]["type"] == "system"
	assert events[4]["subtype"] == "plan.updated"
	assert events[4]["raw"]["payload"] == {"steps": ["a", "b"]}
	assert usage == {"input_tokens": 5, "output_tokens": 1}


def test_read_zcode_events_ends_a_failed_turn_on_its_error(tmp_path: Path) -> None:
	trace = tmp_path / "runner_output.log"
	trace.write_text(
		_zcode_stream("m1", "text_delta", delta="Starting.")
		+ _zcode_line(
			"turn.failed",
			turnPhase="model",
			error={"code": "PROVIDER_RATE_LIMITED", "message": "too many requests"},
		),
		encoding="utf-8",
	)

	lines = trace.read_text(encoding="utf-8").splitlines()
	events = list(read_zcode_events(lines, {}, {}))

	assert events[1]["blocks"] == [{"type": "text", "text": "Starting."}]
	assert events[-1]["type"] == "result"
	assert events[-1]["stop_reason"] == "PROVIDER_RATE_LIMITED"
	assert events[-1]["result_text"] == "too many requests"
	assert events[-1]["num_turns"] == 1


def test_export_trace_site_reads_zcode_runs(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	_write_run(run_dir, _ZCODE_LOG, agent_kind="zcode", trace_format="zcode")
	export_trace_site(run_dir, tmp_path / "site")
	record = _exported_record(tmp_path / "site")
	assert record["meta"]["trace_format"] == "zcode"
	assert record["summary"]["final_result_text"] == "All done."
	assert record["summary"]["num_turns"] == 2
	assert record["summary"]["usage_total"]["cache_read_input_tokens"] == 6


def test_zcode_runs_without_a_recorded_trace_format_are_read_as_zcode(tmp_path: Path) -> None:
	run_dir = tmp_path / "run"
	_write_run(run_dir, _ZCODE_LOG, agent_kind="zcode")
	export_trace_site(run_dir, tmp_path / "site")
	record = _exported_record(tmp_path / "site")
	assert record["meta"]["trace_format"] == "zcode"
	assert record["summary"]["final_result_text"] == "All done."
