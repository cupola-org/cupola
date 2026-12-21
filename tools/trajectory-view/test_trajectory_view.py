"""Tests that trajectory_view prints Claude Code, Codex, DSH and ZCode traces in each view."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import trajectory_view  # noqa: E402

HEADER = "   #  START     TYPE      TOOL        STATUS  TIME     CONTEXT"


def log_line(ts, payload, day="2026-11-25"):
	return f"[{day}T{ts}Z] {json.dumps(payload)}"


def assistant(ts, *blocks, **extra):
	return log_line(ts, {"type": "assistant", "timestamp": f"2026-11-25T{ts}.000Z", "message": {"content": list(blocks), **extra}})


def user(ts, *blocks):
	return log_line(ts, {"type": "user", "timestamp": f"2026-11-25T{ts}.400Z", "message": {"content": list(blocks)}})


LONG = "cd /repo/kondoPrototypes && ./verify-all > /tmp/verify-all.log 2>&1; echo rc=$?; cp /tmp/verify-all.log verify-all.log"

CLAUDE = [
	log_line("03:18:41", {"type": "system", "subtype": "init", "cwd": "/repo"}),
	log_line("03:18:42", {"type": "rate_limit_event"}),
	assistant("03:18:53", {"type": "thinking", "thinking": "I need the .NET 6 SDK."}, {"type": "text", "text": "Installing .NET 6 SDK."}),
	assistant("03:19:05", {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make\n&& echo done", "description": "Build Dafny"}},
		model="claude-opus-5-5", id="msg_1", usage={"input_tokens": 2, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 4, "output_tokens": 40}),
	user("03:19:05", {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "\n".join(f"line {i}" for i in range(8))}),
	assistant("03:19:10", {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": LONG}}),
	log_line("03:19:40", {"type": "tool_progress", "tool_use_id": "t2-heartbeat-0", "parent_tool_use_id": "t2", "elapsed_time_seconds": 30}),
	log_line("03:26:31", {"type": "user", "timestamp": "2026-11-25T03:26:31.000Z", "message": {"content": [
		{"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "rc=0\nVerifying A\nok A\nVerifying B\nok B\nVerifying C\nok C"}]}]},
		"tool_use_result": {"stdout": "rc=0\nVerifying A\nok A\nVerifying B\nok B\nVerifying C\nok C"}}),
	log_line("03:27:40", {"type": "result", "subtype": "success", "num_turns": 17, "total_cost_usd": 0.331364}),
]

CODEX = [
	"[2026-10-23T02:01:05Z] Reading prompt from stdin...",
	log_line("02:01:07", {"type": "thread.started", "thread_id": "abc"}),
	log_line("02:01:11", {"type": "item.completed", "item": {"id": "i0", "type": "reasoning", "text": "**Inspecting the repo**"}}),
	log_line("02:01:12", {"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "/bin/bash -lc 'ls /repo'"}}),
	log_line("02:01:14", {"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "/bin/bash -lc 'ls /repo'", "aggregated_output": "nope\n", "exit_code": 2}}),
	log_line("02:01:15", {"type": "item.started", "item": {"id": "i2", "type": "file_change", "changes": [{"path": "/repo/run.py", "kind": "add"}], "status": "in_progress"}}),
	log_line("02:01:15", {"type": "item.completed", "item": {"id": "i2", "type": "file_change", "changes": [{"path": "/repo/run.py", "kind": "add"}], "status": "completed"}}),
	log_line("02:01:16", {"type": "item.completed", "item": {"id": "i3", "type": "agent_message", "text": "Done."}}),
	log_line("02:01:16", {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 3}}),
]

DSH = [
	"[2026-11-03T08:15:29Z] [llm-deepseek-api-key] model listing loaded 2 model(s)",
	log_line("08:15:30", {"type": "session", "sessionId": "s1", "cwd": "/repo"}),
	log_line("08:15:30", {"type": "status", "phase": "turn_start", "turn": 1}),
	log_line("08:15:30", {"type": "thinking", "text": "Let me look around."}),
	log_line("08:15:30", {"type": "thinking", "text": "  "}),
	log_line("08:15:31", {"type": "tool_call", "callId": "c1", "tool": "bash", "input": {"command": "pwd && ls -la", "description": "Show the directory"}}),
	log_line("08:15:33", {"type": "tool_result", "callId": "c1", "status": "completed", "result": "/repo\ntotal 36"}),
	log_line("08:15:34", {"type": "tool_call", "callId": "c2", "tool": "bash", "input": {"command": "make"}}),
	log_line("08:15:35", {"type": "tool_result", "callId": "c2", "status": "failed", "result": "", "error": {"name": "ShellError", "code": 2, "reason": "make failed"}}),
	log_line("08:21:37", {"type": "final", "text": "Completed the task."}),
]


def zcode(ts, kind, payload, ms):
	return log_line(ts, {"eventId": f"e{ms}", "type": kind, "payload": payload, "sessionId": "z1", "timestamp": 1793705400000 + ms})


def stream(ts, part, ms, **fields):
	return zcode(ts, "model.streaming", {"assistantMessageId": "m1", "kind": part, **fields}, ms)


ZCODE = [
	"[2026-11-03T11:29:56Z] ZCode Built-in skipped (not-due)",
	zcode("11:29:59", "turn.started", {"turnNumber": 0}, 0),
	stream("11:29:59", "reasoning_delta", 100, delta="Let me "),
	stream("11:29:59", "reasoning_delta", 200, delta="look."),
	stream("11:29:59", "text_delta", 300, delta="I'll "),
	stream("11:29:59", "text_delta", 400, delta="start."),
	stream("11:30:00", "tool_input_delta", 500, toolCallId="k1", delta="{\"command\""),
	stream("11:30:00", "tool_call", 600, toolCallId="k1", toolName="Bash", input={"command": "ls -la /repo"}),
	zcode("11:30:00", "tool.updated", {"toolCallId": "k1", "kind": "started"}, 700),
	zcode("11:30:03", "tool.updated", {"toolCallId": "k1", "kind": "progress", "elapsedMs": 3011, "outputBytes": 12}, 3700),
	zcode("11:30:04", "tool.updated", {"toolCallId": "k1", "kind": "result", "result": {"success": True, "content": "total 36\nREADME.md"}}, 4100),
	zcode("11:30:04", "session.updated", {"messageId": "m1"}, 4200),
	log_line("11:41:04", {"type": "result", "sessionId": "z1", "response": "The evaluation is complete."}),
]


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
	monkeypatch.setenv("COLUMNS", "200")

	def run(lines, *args):
		log = tmp_path / "runner_output.log"
		log.write_text("\n".join(lines) + "\n")
		trajectory_view.main([str(log), *args])
		return capsys.readouterr().out.splitlines()

	return run


def test_compact_is_the_default_and_prints_one_row_per_step(run):
	assert run(CLAUDE) == run(CLAUDE, "--compact") == [
		HEADER,
		"   1  03:18:53  thinking  -           -       -        I need the .NET 6 SDK.",
		"   2  03:18:53  text      -           -       -        Installing .NET 6 SDK.",
		"   3  03:19:05  call      Bash        fail    0.4s     make && echo done",
		"   4  03:19:10  call      Bash        ok      7m21s    " + LONG[:77] + "...",
		"   5  03:27:40  done      -           ok      -        success, 17 turns, $0.33",
	]


def test_compact_context_width_is_configurable(run):
	assert run(CLAUDE, "--width", "20")[4].endswith("  cd /repo/kondoPro...")


def test_expanded_shows_inputs_in_full_and_the_ends_of_the_output(run):
	out = run(CLAUDE, "--expanded")
	bash = out.index("#3  03:19:05  call  Bash  fail  0.4s")
	assert out[bash + 1 : bash + 9] == [
		"\tmake", "\t&& echo done", "\tdescription: Build Dafny",
		"\t-> line 0", "\t   line 1", "\t   ... 4 more lines ...", "\t   line 6", "\t   line 7",
	]
	verify = out.index("#4  03:19:10  call  Bash  ok  7m21s")
	assert out[verify + 1] == "\t" + LONG
	assert out[verify + 2 : verify + 7] == ["\t-> rc=0", "\t   Verifying A", "\t   ... 3 more lines ...", "\t   Verifying C", "\t   ok C"]
	assert "#2  03:18:53  text" in out and "\tInstalling .NET 6 SDK." in out


def test_expanded_keeps_three_lines_of_text(run):
	long_text = assistant("03:18:53", {"type": "text", "text": "\n".join(f"para {i}" for i in range(6))})
	out = run([long_text], "--expanded")
	assert out == ["#1  03:18:53  text", "\tpara 0", "\tpara 1", "\tpara 2 ..."]


def test_verbose_prints_every_field_progress_and_the_whole_output(run):
	out = run(CLAUDE, "--verbose")
	assert out[0] == "--- line 1  03:18:41  system/init"
	assert "\tcwd: /repo" in out
	assert "--- line 2  03:18:42  rate_limit_event" in out
	bash = out.index("#3  03:19:05 -> 03:19:05  call  Bash  fail (is_error=true)  0.4s")
	assert out[bash - 1] == "=" * 79
	assert out[bash + 1 : bash + 5] == ["\tmodel: claude-opus-5-5", "\tmessage: msg_1", "\ttokens: in 2, cache-read 300, cache-write 4, out 40", "\tid: t1"]
	assert all(f"\t\tline {i}" in out for i in range(8))
	verify = out.index("#4  03:19:10 -> 03:26:31  call  Bash  ok (is_error=false)  7m21s")
	assert "\tprogress (1)" in out[verify:]
	assert "\t\t03:19:40  heartbeat-0  30s" in out[verify:]
	assert "\toutput (7 lines, 55 chars)" in out[verify:]
	# Fields printed above are marked, not repeated.
	assert "\t\ttool_use_result.stdout: (shown above)" in out[verify:]
	assert "\t\telapsed_time_seconds: 30" in out[verify:]
	assert out[-1] == "=" * 79


def test_codex_trace_is_detected_and_shows_exit_codes(run):
	assert run(CODEX) == [
		HEADER,
		"   1  02:01:05  log       -           -       -        Reading prompt from stdin...",
		"   2  02:01:11  thinking  -           -       -        **Inspecting the repo**",
		"   3  02:01:12  call      shell       fail    2s       ls /repo",
		"   4  02:01:15  call      edit        ok      0s       /repo/run.py",
		"   5  02:01:16  text      -           -       -        Done.",
		"   6  02:01:16  done      -           ok      -        turn completed, input_tokens 10, output_tokens 3",
	]
	expanded = run(CODEX, "--expanded")
	assert expanded[expanded.index("#3  02:01:12  call  shell  fail (exit 2)  2s") + 1 :][:2] == ["\tls /repo", "\t-> nope"]
	assert "--- line 2  02:01:07  thread.started" in run(CODEX, "--verbose")


def test_dsh_trace_is_detected_and_failed_tools_carry_their_error(run):
	assert run(DSH) == [
		HEADER,
		"   1  08:15:29  log       -           -       -        [llm-deepseek-api-key] model listing loaded 2 model(s)",
		"   2  08:15:30  thinking  -           -       -        Let me look around.",
		"   3  08:15:31  call      bash        ok      2s       pwd && ls -la",
		"   4  08:15:34  call      bash        fail    1s       make",
		"   5  08:21:37  done      -           ok      -        Completed the task.",
	]
	expanded = run(DSH, "--expanded")
	assert expanded[expanded.index("#4  08:15:34  call  bash  fail  1s") + 2] == "\t-> ShellError 2: make failed"
	verbose = run(DSH, "--verbose")
	assert "--- line 3  08:15:30  status/turn_start" in verbose and "--- line 5  08:15:30  thinking" in verbose


def test_zcode_deltas_are_joined_and_tool_updates_belong_to_their_call(run):
	assert run(ZCODE) == [
		HEADER,
		"   1  11:29:56  log       -           -       -        ZCode Built-in skipped (not-due)",
		"   2  11:30:00  thinking  -           -       -        Let me look.",
		"   3  11:30:00  text      -           -       -        I'll start.",
		"   4  11:30:00  call      Bash        ok      3.5s     ls -la /repo",
		"   5  11:41:04  done      -           ok      -        The evaluation is complete.",
	]
	verbose = run(ZCODE, "--verbose")
	call = verbose.index("#4  11:30:00 -> 11:30:04  call  Bash  ok (is_error=false)  3.5s")
	assert "\t\t11:30:03  progress  3s, 12 bytes" in verbose[call:]
	assert "\tdeltas: 2" in verbose and "\tlines: 3-4" in verbose
	assert "--- line 12  11:30:04  session.updated" in verbose


def test_a_run_directory_reads_its_trace_and_recorded_format(tmp_path, capsys):
	(tmp_path / "runner_output.log").write_text("\n".join(DSH) + "\n")
	(tmp_path / "result.jsonl").write_text(json.dumps({"trace_format": "raw"}) + "\n")
	trajectory_view.main([str(tmp_path)])
	out = capsys.readouterr().out.splitlines()
	assert [row.split()[2] for row in out[1:]] == ["log"] + ["json"] * 9


def test_format_option_overrides_detection(run):
	assert run(CODEX, "--format", "raw")[2].split()[2] == "json"


def test_a_missing_trace_is_a_one_line_error(tmp_path):
	with pytest.raises(SystemExit) as exit:
		trajectory_view.main([str(tmp_path)])
	assert exit.value.code == f"trajectory_view: no trace file at {tmp_path / 'runner_output.log'}"


def test_secrets_in_the_environment_are_redacted(run, monkeypatch):
	monkeypatch.setenv("MY_API_KEY", "sk-supersecret123")
	out = run([assistant("03:18:53", {"type": "text", "text": "token sk-supersecret123"})])
	assert out[1].endswith("token [REDACTED]")


def codex_call(i, command):
	item = {"id": f"c{i}", "type": "command_execution", "command": command, "aggregated_output": "", "exit_code": 0}
	return [log_line(f"02:0{i}:00", {"type": "item.started", "item": item}), log_line(f"02:0{i}:01", {"type": "item.completed", "item": item})]


def test_codex_commands_are_shown_as_they_ran(run):
	lines = [log_line("02:00:00", {"type": "thread.started"})]
	lines += codex_call(1, '/bin/bash -lc "find / -maxdepth 5 \\\\( -name \\"*.log\\" \\\\)"')
	lines += codex_call(2, "/bin/bash -lc \"tail -12 log\"' | cat'")
	lines += codex_call(3, "/bin/bash -lc ls")
	expanded = run(lines, "--expanded")
	assert '\tfind / -maxdepth 5 \\( -name "*.log" \\)' in expanded
	assert "\ttail -12 log | cat" in expanded
	assert "\tls" in expanded


def test_claude_heartbeats_are_timed_from_the_call_not_the_log_line(run):
	lines = [
		assistant("03:19:10", {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "sleep 60"}}),
		log_line("03:25:00", {"type": "tool_progress", "tool_use_id": "t-heartbeat-0", "parent_tool_use_id": "t", "elapsed_time_seconds": 30}),
	]
	assert "\t\t03:19:40  heartbeat-0  30s" in run(lines, "--verbose")


def test_an_empty_thinking_block_is_no_step(run):
	lines = [assistant("03:18:53", {"type": "thinking", "thinking": "", "signature": "abc"}, {"type": "text", "text": "Hi."})]
	assert run(lines)[1:] == ["   1  03:18:53  text      -           -       -        Hi."]
	assert "--- line 1  03:18:53  assistant/thinking (empty)" in run(lines, "--verbose")


def test_a_result_logged_before_its_call_joins_the_call(run):
	lines = [
		user("03:19:05", {"type": "tool_result", "tool_use_id": "t", "content": "done"}),
		assistant("03:19:06", {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "make"}}),
	]
	out = run(lines)
	assert len(out) == 2 and out[1].split()[2:5] == ["call", "Bash", "ok"]


def test_zcode_verbose_prints_every_stream_line(run):
	verbose = run(ZCODE, "--verbose")
	stream = verbose.index("\tstream (2 lines; each row shows what changed since the row before)")
	assert verbose[stream + 1].startswith("\t\tline 3  eventId=e100  type=model.streaming  payload.assistantMessageId=m1")
	assert verbose[stream + 2] == "\t\tline 4  eventId=e200  payload.delta=look.  timestamp=1793705400200"


MALFORMED = [
	log_line("03:00:00", {"type": "system", "subtype": "init"}),
	log_line("03:00:01", {"type": "assistant", "timestamp": 1793975908678, "message": {"content": [{"type": "tool_use", "id": ["x"], "name": "Bash", "input": "ls"}]}}),
	log_line("03:00:02", {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": ["x"], "content": [{"type": "image"}, 5, None, {"text": None}]}]}}),
	log_line("03:00:03", {"type": "assistant", "timestamp": "not a time", "message": {"content": [{"type": "text", "text": ["a"]}, {"type": "thinking", "thinking": {"a": 1}}]}}),
	log_line("03:00:04", {"type": "tool_progress", "parent_tool_use_id": ["x"], "elapsed_time_seconds": "30"}),
	"[2026-11-25T03:00:05Z] " + "[" * 100000 + "]" * 100000,
	log_line("03:00:06", {"type": "user", "message": {"content": [{"type": "text", "text": json.loads("{}")}]}, "deep": {"a": {"a": {"a": {}}}}}),
]


def test_malformed_events_do_not_crash_any_view(run):
	deep = node = {}
	for _ in range(3000):
		node["a"] = {}
		node = node["a"]
	lines = MALFORMED + ["[2026-11-25T03:00:07Z] " + json.dumps({"type": "result", "deep": deep})]
	for mode in ("--compact", "--expanded", "--verbose"):
		for fmt in ("claude_code", "codex", "dsh", "zcode", "raw"):
			assert run(lines, mode, "--format", fmt)
	compact = run(lines)
	# An epoch timestamp is read as one; an input that is no object is kept as its arguments.
	assert compact[1].split()[1:5] == ["14:38:28", "call", "Bash", "ok"] and compact[1].endswith("  ls")
	assert compact[2].endswith('  ["a"]') and compact[3].endswith('  {"a": 1}')
	# A timestamp that is no time falls back to the log line's.
	assert run([log_line("03:00:03", {"type": "assistant", "timestamp": "bad", "message": {"content": [{"type": "text", "text": "x"}]}})])[1].split()[1] == "03:00:03"


def test_zcode_values_that_are_no_time_or_number_do_not_crash(run):
	lines = [
		zcode("11:30:00", "model.streaming", {"assistantMessageId": "m1", "kind": "tool_call", "toolCallId": ["k"], "toolName": "Bash", "input": {"command": "ls"}}, 0),
		log_line("11:30:01", {"eventId": "e", "type": "tool.updated", "payload": {"toolCallId": ["k"], "kind": "progress", "elapsedMs": "100"}, "timestamp": 1e20}),
		log_line("11:30:02", {"eventId": "f", "type": "tool.updated", "payload": {"toolCallId": ["k"], "kind": "result", "result": {"content": "ok"}}, "timestamp": float("nan")}),
	]
	for mode in ("--compact", "--expanded", "--verbose"):
		assert run(lines, mode)
	assert "\t\t11:30:01  progress  0s, ? bytes" in run(lines, "--verbose")


def test_width_below_four_is_rejected(tmp_path):
	(tmp_path / "runner_output.log").write_text("")
	with pytest.raises(SystemExit) as exit:
		trajectory_view.main([str(tmp_path), "--width", "1"])
	assert exit.value.code == 2


def test_a_reader_that_stops_early_ends_the_output_quietly(tmp_path):
	import subprocess
	(tmp_path / "runner_output.log").write_text("\n".join(CLAUDE * 3000) + "\n")
	script = Path(trajectory_view.__file__)
	p = subprocess.run(["bash", "-o", "pipefail", "-c", f"{sys.executable} {script} {tmp_path} --expanded | head -1"], capture_output=True, text=True)
	assert p.returncode == 0 and p.stderr == "" and p.stdout.startswith("#1")
