from __future__ import annotations

import functools
import json
import os
import re
import shutil
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

RUNNER_LOG = "runner_output.log"
RUN_RESULT = "result.jsonl"
TASK_RESULT = "task_result.json"
INDEX_FILE = "index.json"
ORACLE_EVALUATIONS_DIR = "oracle-evaluations"
EVALUATION_RECORD = "evaluation.json"
_TIMESTAMP_PREFIX = re.compile(r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\]\s+")
_CLAUDE_SYSTEM_EVENTS = {"init", "task_started", "task_notification"}
# Runs recorded before trace_format was saved with the result.
_LEGACY_TRACE_FORMATS = {
	"claude": "claude_code",
	"claude_non_api": "claude_code",
	"codex": "codex",
	"codex_non_api": "codex",
	"deepseek": "dsh",
	"zcode": "zcode",
}
_RAW_CHUNK_LINES = 200
# Formats parsed into the viewer's message blocks, so the summary reads them the same way.
_MESSAGE_BLOCK_FORMATS = {"claude_code", "dsh", "zcode"}
# DSH tools the viewer has a special display for, under the names it knows.
_DSH_TOOL_NAMES = {"bash": "Bash"}
# DSH and ZCode cache counters, under the names the summary reads.
_CAMEL_USAGE_ALIASES = {
	"cacheReadTokens": "cache_read_input_tokens",
	"cacheWriteTokens": "cache_write_input_tokens",
}
# ZCode events that only report progress or bookkeeping, which the viewer leaves out.
_ZCODE_PROGRESS_EVENTS = {
	"checkpoint.created",
	"session.titleUpdated",
	"session.updated",
	"streamRecovery.updated",
	"turn.started",
}


def export_trace_site(run_dir: Path, output_dir: Path) -> Path:
	run_dir = run_dir.expanduser().resolve()
	output_dir = output_dir.expanduser().resolve()
	if not run_dir.is_dir():
		raise ValueError(f"run directory does not exist: {run_dir}")

	run_result = _read_last_jsonl(run_dir / RUN_RESULT)
	task_result = _read_json(run_dir / TASK_RESULT)
	secrets = environment_secrets()
	trace_format = _trace_format(run_result)
	reader = trace_reader(trace_format)
	log_path = run_dir / RUNNER_LOG
	events, usage = (
		_parse_with(reader, log_path, secrets)
		if reader is not None
		else parse_raw_trace(log_path, secrets=secrets)
	)
	record = _build_record(
		run_dir,
		run_result,
		task_result,
		events,
		usage,
		trace_format,
		secrets,
	)

	data_dir = output_dir / "data"
	data_dir.mkdir(parents=True, exist_ok=True)
	_copy_assets(output_dir)

	run_id = str(record["meta"]["run_id"])
	(data_dir / f"{run_id}.json").write_text(
		json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8"
	)
	_update_index(data_dir / INDEX_FILE, record["index_row"])
	return output_dir / "index.html"


def split_trace_line(raw_line: str) -> tuple[str | None, str, dict[str, Any] | None]:
	"""Splits a runner log line into its timestamp, text, and JSON object, which is None if the line
	holds none.
	"""
	line = raw_line.strip()
	timestamp: str | None = None
	match = _TIMESTAMP_PREFIX.match(line)
	if match:
		timestamp = match.group(1)
		line = line[match.end() :]
	try:
		payload = json.loads(line)
	except json.JSONDecodeError:
		payload = None
	return timestamp, line, payload if isinstance(payload, dict) else None


def read_codex_events(
	lines: Iterable[str],
	secrets: Mapping[str, str],
	usage: dict[str, int],
	*,
	started: bool = False,
) -> Iterator[dict[str, Any]]:
	"""Yields Codex items as they complete, and as they start if started is set."""
	session_id: str | None = None
	for raw_line in lines:
		timestamp, _, payload = split_trace_line(raw_line)
		if payload is None:
			continue

		event_type = str(payload.get("type", "unknown"))
		if event_type == "thread.started":
			session_id = str(payload.get("thread_id") or "default")
			yield _codex_event(payload, timestamp, session_id, secrets)
		elif event_type == "item.completed" or (started and event_type == "item.started"):
			yield _codex_event(payload, timestamp, session_id or "default", secrets)
		elif event_type == "turn.completed" and isinstance(payload.get("usage"), dict):
			usage.clear()
			usage.update(
				{
					str(key): int(value)
					for key, value in payload["usage"].items()
					if key in {"input_tokens", "output_tokens"} and isinstance(value, int)
				}
			)


def read_claude_events(
	lines: Iterable[str], secrets: Mapping[str, str], usage: dict[str, int]
) -> Iterator[dict[str, Any]]:
	"""Yields viewer events for Claude Code's stream-json lines, and adds each assistant message's
	token usage to usage.

	It keeps the assistant, user and result events, and the system events whose subtype is in
	_CLAUDE_SYSTEM_EVENTS. Each session gets an index in the order it first appears. A system event
	that has a task_id and no task_type gets the type from an earlier event for the same task.
	"""
	session_indexes: dict[str, int] = {}
	agent_task_types: dict[tuple[str, str], str] = {}

	for raw_line in lines:
		timestamp, _, payload = split_trace_line(raw_line)
		if payload is None:
			continue

		event_type = payload.get("type")
		if event_type not in {"system", "assistant", "user", "result"}:
			continue
		if event_type == "system" and payload.get("subtype") not in _CLAUDE_SYSTEM_EVENTS:
			continue
		session_id = str(payload.get("session_id") or "default")
		session_idx = session_indexes.setdefault(session_id, len(session_indexes))
		event_timestamp = payload.get("timestamp") or timestamp
		event = _claude_event(
			payload,
			str(event_timestamp) if event_timestamp else None,
			session_id,
			session_idx,
			secrets,
		)
		if event_type == "system":
			agent_task_id = payload.get("task_id")
			agent_task_type = payload.get("task_type")
			if isinstance(agent_task_id, str):
				agent_task_key = (session_id, agent_task_id)
				if isinstance(agent_task_type, str):
					agent_task_types[agent_task_key] = agent_task_type
				else:
					agent_task_type = agent_task_types.get(agent_task_key)
			if isinstance(agent_task_type, str):
				event["task_type"] = agent_task_type
		yield event
		if event_type == "assistant":
			message = payload.get("message")
			raw_usage = message.get("usage") if isinstance(message, dict) else None
			if isinstance(raw_usage, dict):
				for key, value in raw_usage.items():
					if isinstance(value, int):
						usage[str(key)] = usage.get(str(key), 0) + value


def _claude_event(
	payload: dict[str, Any],
	timestamp: str | None,
	session_id: str,
	session_idx: int,
	secrets: Mapping[str, str],
) -> dict[str, Any]:
	"""Converts one Claude Code event into a viewer event.

	A system event keeps its redacted payload in raw. An assistant or user event keeps its content
	blocks, its usage and its model. A result event keeps its duration, turn count, cost, stop
	reason, usage and final text.
	"""
	event_type = str(payload["type"])
	event: dict[str, Any] = {
		"ts": timestamp,
		"type": event_type,
		"session_id": session_id,
		"session_idx": session_idx,
		"parent_tool_use_id": payload.get("parent_tool_use_id"),
	}
	if event_type == "system":
		event["subtype"] = payload.get("subtype") or "info"
		event["raw"] = _redact_value(payload, secrets)
	elif event_type in {"assistant", "user"}:
		event["uuid"] = payload.get("uuid")
		message = payload.get("message")
		message = message if isinstance(message, dict) else {}
		blocks = message.get("content")
		event["blocks"] = _redact_value(blocks if isinstance(blocks, list) else [], secrets)
		if isinstance(message.get("usage"), dict):
			event["usage"] = message["usage"]
		if message.get("model"):
			event["model"] = message["model"]
	else:
		event.update(
			subtype=payload.get("subtype"),
			duration_ms=payload.get("duration_ms"),
			num_turns=payload.get("num_turns"),
			total_cost_usd=payload.get("total_cost_usd"),
			stop_reason=payload.get("stop_reason"),
			usage=_redact_value(payload.get("usage", {}), secrets),
			result_text=redact_secrets(str(payload.get("result") or ""), secrets),
		)
	return event


def _codex_event(
	payload: dict[str, Any],
	timestamp: str | None,
	session_id: str,
	secrets: Mapping[str, str],
) -> dict[str, Any]:
	event_type = str(payload.get("type", "unknown"))
	event: dict[str, Any] = {
		"type": "system",
		"subtype": event_type.replace(".", "_"),
		"ts": timestamp,
		"session_id": session_id,
		"session_idx": 0,
		"parent_tool_use_id": None,
	}
	item = payload.get("item")
	if not isinstance(item, dict):
		if event_type == "thread.started":
			event["subtype"] = "init"
			event["raw"] = {"thread_id": redact_secrets(session_id, secrets)}
		return event

	item_type = str(item.get("type", "item"))
	event.update(
		type="codex_item",
		subtype=item_type,
		phase=event_type.removeprefix("item."),
	)
	event["item"] = _redact_value(item, secrets)
	return event


def read_dsh_events(
	lines: Iterable[str], secrets: Mapping[str, str], usage: dict[str, int]
) -> Iterator[dict[str, Any]]:
	"""Reads DSH's --json events into the message blocks the viewer renders."""
	session_id = "default"
	turns = 0
	stop_reason: str | None = None
	for raw_line in lines:
		timestamp, _, payload = split_trace_line(raw_line)
		if payload is None:
			continue
		# Read run-wide fields from any event, so they survive DSH moving them.
		session_id = str(payload.get("sessionId") or session_id)
		if isinstance(turn := payload.get("turn"), int):
			turns = max(turns, turn)
		if isinstance(raw_usage := payload.get("usage"), dict):
			for key, value in raw_usage.items():
				if isinstance(value, int):
					name = _usage_key(str(key))
					usage[name] = usage.get(name, 0) + value
		if isinstance(reason := payload.get("reason"), dict) and reason.get("kind"):
			stop_reason = str(reason["kind"])
		event = _dsh_event(payload, timestamp, session_id, secrets)
		if event is None:
			continue
		if event["type"] == "result":
			event["num_turns"] = turns
			event["stop_reason"] = event.get("stop_reason") or stop_reason
		yield event


def _usage_key(key: str) -> str:
	"""Names a DSH or ZCode usage counter the way the summary reads it, as in inputTokens ->
	input_tokens.
	"""
	return _CAMEL_USAGE_ALIASES.get(key) or re.sub(r"(?<!^)(?=[A-Z])", "_", key).lower()


def _dsh_event(
	payload: dict[str, Any],
	timestamp: str | None,
	session_id: str,
	secrets: Mapping[str, str],
) -> dict[str, Any] | None:
	"""Maps one DSH event onto a viewer event, or None for progress events.

	Events this version does not know are kept as system events.
	"""
	event: dict[str, Any] = {
		"ts": timestamp,
		"session_id": session_id,
		"session_idx": 0,
		"parent_tool_use_id": None,
	}
	event_type = str(payload.get("type") or "unknown")
	text = redact_secrets(str(payload.get("text") or ""), secrets)
	if event_type == "session":
		raw = {"session_id": session_id, "cwd": payload.get("cwd")}
		event.update(type="system", subtype="init", raw=_redact_value(raw, secrets))
	elif event_type in {"thinking", "text"} and not text.strip():
		return None
	elif event_type == "thinking":
		event.update(type="assistant", blocks=[{"type": "thinking", "thinking": text}])
	elif event_type == "text":
		event.update(type="assistant", blocks=[{"type": "text", "text": text}])
	elif event_type == "tool_call":
		arguments = payload.get("input")
		# DSH keeps arguments that JSON cannot round-trip as their raw text.
		if not isinstance(arguments, dict):
			arguments = {"arguments": arguments} if arguments not in (None, "") else {}
		block = {
			"type": "tool_use",
			"id": payload.get("callId"),
			"name": _DSH_TOOL_NAMES.get(str(payload.get("tool")), payload.get("tool")),
			"input": _redact_value(arguments, secrets),
		}
		event.update(type="assistant", blocks=[block])
	elif event_type == "tool_result":
		content = str(payload.get("result") or "")
		error = payload.get("error")
		if isinstance(error, dict):
			detail = " ".join(str(error[key]) for key in ("name", "code") if error.get(key))
			detail += f": {error['reason']}" if error.get("reason") else ""
			content = f"{content}\n{detail}" if content else detail
		# A completed status only means the tool returned. A shell command in it may still have
		# failed.
		block = {
			"type": "tool_result",
			"tool_use_id": payload.get("callId"),
			"content": redact_secrets(content, secrets),
			"is_error": payload.get("status") != "completed" or isinstance(error, dict),
		}
		event.update(type="user", blocks=[block])
	elif event_type == "final":
		event.update(type="result", result_text=text)
	elif event_type == "error":
		# A run that fails outside a turn ends on an error event and has no final event.
		message = redact_secrets(str(payload.get("message") or ""), secrets)
		event.update(
			type="result", result_text=message, stop_reason=str(payload.get("code") or "error")
		)
	elif event_type == "status":
		return None
	else:
		event.update(type="system", subtype=event_type, raw=_redact_value(payload, secrets))
	return event


def read_zcode_events(
	lines: Iterable[str], secrets: Mapping[str, str], usage: dict[str, int]
) -> Iterator[dict[str, Any]]:
	"""Reads ZCode's stream-json events into the message blocks the viewer renders.

	ZCode streams each reply in small deltas. They are joined into one block per reasoning or text
	run of each reply.
	"""
	# Events made from the current line, yielded once it is read.
	out: list[dict[str, Any]] = []
	# Maps a reply id to its delta kind, joined parts and the timestamp of the first part.
	pending: dict[str, tuple[str, list[str], str | None]] = {}
	replies: set[str] = set()
	session_id: str | None = None
	stop_reason: str | None = None

	def emit(event_type: str, timestamp: str | None, **fields: Any) -> None:
		if event_type == "result":
			fields["num_turns"] = len(replies)
		out.append(
			{
				"type": event_type,
				"ts": timestamp,
				"session_id": session_id,
				"session_idx": 0,
				"parent_tool_use_id": None,
				**fields,
			}
		)

	def flush(reply: str) -> None:
		if reply not in pending:
			return
		kind, parts, timestamp = pending.pop(reply)
		text = redact_secrets("".join(parts), secrets)
		if not text.strip():
			return
		block = (
			{"type": "thinking", "thinking": text}
			if kind == "reasoning_delta"
			else {"type": "text", "text": text}
		)
		emit("assistant", timestamp, blocks=[block])

	def read(raw_line: str) -> None:
		nonlocal session_id, stop_reason
		timestamp, _, payload = split_trace_line(raw_line)
		if payload is None:
			return
		if session_id is None:
			session_id = str(payload.get("sessionId") or "default")
			emit("system", timestamp, subtype="init", raw={"session_id": session_id})
		event_type = str(payload.get("type") or "unknown")
		body = _as_dict(payload.get("payload"))
		kind = str(body.get("kind") or "")

		if event_type == "model.streaming":
			reply = str(body.get("assistantMessageId") or "")
			replies.add(reply)
			# Tool input deltas are repeated whole in the tool_call that follows.
			if kind.endswith("_delta") and kind != "tool_input_delta":
				if pending.get(reply, (kind,))[0] != kind:
					flush(reply)
				pending.setdefault(reply, (kind, [], timestamp))[1].append(
					str(body.get("delta") or "")
				)
				return
			flush(reply)
			if kind == "tool_call":
				arguments = body.get("input")
				if not isinstance(arguments, dict):
					arguments = {"arguments": arguments} if arguments not in (None, "") else {}
				block = {
					"type": "tool_use",
					"id": body.get("toolCallId"),
					"name": body.get("toolName"),
					"input": _redact_value(arguments, secrets),
				}
				emit("assistant", timestamp, blocks=[block])
			return

		for reply in list(pending):
			flush(reply)
		if event_type == "tool.updated":
			if kind not in {"result", "error"}:
				return
			result = _as_dict(body.get("result"))
			content = result.get("content", "")
			if not isinstance(content, str):
				content = json.dumps(content, ensure_ascii=False)
			error = body.get("error")
			if isinstance(error, dict):
				detail = ": ".join(str(error[key]) for key in ("code", "message") if error.get(key))
				content = f"{content}\n{detail}" if content else detail
			block = {
				"type": "tool_result",
				"tool_use_id": body.get("toolCallId"),
				"content": redact_secrets(content, secrets),
				"is_error": kind == "error" or result.get("success") is False,
			}
			emit("user", timestamp, blocks=[block])
		elif event_type == "turn.completed":
			stop_reason = str(body.get("resultType") or stop_reason or "") or None
			if isinstance(raw_usage := body.get("usage"), dict):
				for key, value in raw_usage.items():
					if isinstance(value, int):
						name = _usage_key(str(key))
						usage[name] = usage.get(name, 0) + value
		elif event_type == "turn.failed":
			error = _as_dict(body.get("error"))
			emit(
				"result",
				timestamp,
				result_text=redact_secrets(str(error.get("message") or ""), secrets),
				stop_reason=str(error.get("code") or "error"),
			)
		elif event_type == "result":
			# The closing summary line. Its usage repeats what the turns reported.
			text = redact_secrets(str(payload.get("response") or ""), secrets)
			emit("result", timestamp, result_text=text, stop_reason=stop_reason)
		elif event_type not in _ZCODE_PROGRESS_EVENTS:
			emit("system", timestamp, subtype=event_type, raw=_redact_value(payload, secrets))

	for raw_line in lines:
		read(raw_line)
		yield from out
		out.clear()
	for reply in list(pending):
		flush(reply)
	yield from out


TraceReader = Callable[[Iterable[str], Mapping[str, str], dict[str, int]], Iterator[dict[str, Any]]]


def trace_reader(trace_format: str, *, live: bool = False) -> TraceReader | None:
	"""Returns the line-by-line reader for a trace format, or None for raw logs.

	Codex writes each command twice, when it starts and when it completes, and the reader keeps only
	the completed one. live also keeps the started one, so a run being followed shows a long command
	before it ends.
	"""
	if live and trace_format == "codex":
		return functools.partial(read_codex_events, started=True)
	readers: dict[str, TraceReader] = {
		"claude_code": read_claude_events,
		"codex": read_codex_events,
		"dsh": read_dsh_events,
		"zcode": read_zcode_events,
	}
	return readers.get(trace_format)


def turn_count(trace_format: str, events: Sequence[Mapping[str, Any]]) -> int | None:
	"""Counts the agent's turns in the events a trace reader made.

	Claude Code, DSH and ZCode report their turns in result events. A Codex trace counts its
	agent_message items. A raw log, or a trace with no result event that reports turns, gives None.
	"""
	if trace_format == "codex":
		return sum(1 for event in events if event.get("subtype") == "agent_message")
	if trace_format not in _MESSAGE_BLOCK_FORMATS:
		return None
	reported = [event.get("num_turns") for event in events if event.get("type") == "result"]
	turns = [value for value in reported if isinstance(value, int)]
	return sum(turns) if turns else None


def final_text(events: Sequence[Mapping[str, Any]]) -> str:
	"""Returns the agent's last message in the events a trace reader made.

	That is the text of the last result event that has some, or else the last text the agent wrote,
	either a text block or a Codex agent_message item. It is empty when the agent wrote none.
	"""
	for event in reversed(events):
		if event.get("type") == "result" and event.get("result_text"):
			return str(event["result_text"])
	for event in reversed(events):
		item = _as_dict(event.get("item"))
		if event.get("type") == "codex_item" and item.get("type") == "agent_message":
			return str(item.get("text") or "")
		blocks = event.get("blocks") if event.get("type") == "assistant" else None
		texts = [
			str(block.get("text") or "")
			for block in (blocks if isinstance(blocks, list) else [])
			if isinstance(block, dict) and block.get("type") == "text"
		]
		if texts:
			return "\n".join(texts)
	return ""


def _parse_with(
	reader: TraceReader, path: Path, secrets: Mapping[str, str] | None
) -> tuple[list[dict[str, Any]], dict[str, int]]:
	if not path.is_file():
		raise ValueError(f"runner log does not exist: {path}")
	usage: dict[str, int] = {}
	lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
	return list(reader(lines, secrets or {}, usage)), usage


def _as_dict(value: Any) -> dict[str, Any]:
	return value if isinstance(value, dict) else {}


def _build_record(
	run_dir: Path,
	run_result: dict[str, Any],
	task_result: dict[str, Any],
	events: list[dict[str, Any]],
	usage: dict[str, int],
	trace_format: str,
	secrets: Mapping[str, str],
) -> dict[str, Any]:
	"""Builds the JSON record the viewer loads for one run.

	The record holds the run's metadata, its row in index.json, a summary, the sessions, the oracle
	result, the prompt and the events. The oracle result is the newest one under oracle-evaluations/
	when the run was evaluated again, and the run's own otherwise. expected_score is the number of
	phases in that result. The goal, the oracle result and the prompt are redacted with secrets
	here, and the events arrive redacted.
	"""
	runtime_value = run_result.get("runtime")
	runtime: dict[str, Any] = runtime_value if isinstance(runtime_value, dict) else {}
	agent_value = run_result.get("agent")
	agent: dict[str, Any] = agent_value if isinstance(agent_value, dict) else {}
	reasoning_effort_value = agent.get("reasoning_effort")
	reasoning_effort = reasoning_effort_value if isinstance(reasoning_effort_value, str) else None
	oracle, was_reevaluated = _current_oracle_result(run_dir, task_result)
	phases_value = oracle.get("phases")
	phases: list[Any] = phases_value if isinstance(phases_value, list) else []
	task_id = str(run_result.get("id") or task_result.get("id") or run_dir.name)
	started_at = run_result.get("started_at")
	run_id = _safe_run_id(f"{task_id}-{started_at or run_dir.name}")
	model = str(agent.get("model", "unknown"))
	agent_kind = str(run_result.get("agent_kind", "unknown"))
	runtime_mode = str(runtime.get("mode", "unknown"))
	score = oracle.get("score")
	expected_score = len(phases)
	score_ratio = (
		float(score) / expected_score
		if isinstance(score, (int, float)) and expected_score
		else None
	)
	result_events = [event for event in events if event.get("type") == "result"]
	result_event = result_events[-1] if result_events else {}
	turns = turn_count(trace_format, events) or 0
	total_cost = result_event.get("total_cost_usd")
	total_cost = float(total_cost) if isinstance(total_cost, (int, float)) else None
	sessions = _sessions(events, model)
	meta = {
		"run_id": run_id,
		"case_id": task_id,
		"trace_format": trace_format,
		"prompt_profile": run_result.get("prompt_profile") or "unknown",
		"status": (
			oracle.get("status")
			if was_reevaluated
			else task_result.get("status") or run_result.get("status")
		),
		"agent_kind": agent_kind,
		"model": model,
		"reasoning_effort": reasoning_effort,
		"runtime": runtime_mode,
		"started_at": started_at,
		"finished_at": run_result.get("finished_at"),
		"duration_ms": run_result.get("duration_ms"),
		"score": score,
		"expected_score": expected_score,
		"event_count": len(events),
	}
	index_row = {
		"run_id": run_id,
		"prompt_profile": meta["prompt_profile"],
		"case_id": task_id,
		"model": model,
		"agent_kind": agent_kind,
		"reasoning_effort": reasoning_effort,
		"trace_format": trace_format,
		"runtime": runtime_mode,
		"status": meta["status"],
		"score_ratio": score_ratio,
		"score": score,
		"expected_score": expected_score,
		"duration_ms": run_result.get("duration_ms"),
		"num_turns": turns,
		"session_count": len(sessions),
		"total_cost_usd": total_cost,
		"started_at": started_at,
	}
	prompt_path = next(run_dir.glob("run_prompt_*.md"), None)
	prompt = prompt_path.read_text(encoding="utf-8") if prompt_path else ""
	summary: dict[str, Any] = {
		"agent_exit_code": agent.get("exit_code"),
		"prompt_profile": run_result.get("prompt_profile"),
		"usage": usage,
		"usage_total": {
			"input_tokens": usage.get("input_tokens"),
			"output_tokens": usage.get("output_tokens"),
			"cache_creation_input_tokens": usage.get(
				"cache_creation_input_tokens", usage.get("cache_write_input_tokens")
			),
			"cache_read_input_tokens": usage.get(
				"cache_read_input_tokens", usage.get("cached_input_tokens")
			),
		},
		"models": [model],
		"session_count": len(sessions),
		"session_ids": [session["session_id"] for session in sessions],
		"num_turns": turns,
	}
	if trace_format in _MESSAGE_BLOCK_FORMATS:
		init_raw = _claude_init(events)
		summary.update(
			tools_offered=sessions[0]["tools"],
			permission_mode=sessions[0]["permission_mode"],
			cwd=sessions[0]["cwd"],
			claude_code_version=init_raw.get("claude_code_version"),
			duration_ms=sum(
				duration
				for event in result_events
				if isinstance((duration := event.get("duration_ms")), int)
			),
			total_cost_usd=total_cost,
			stop_reasons=[
				reason
				for event in result_events
				if isinstance((reason := event.get("stop_reason")), str) and reason
			],
			final_result_text=result_event.get("result_text"),
		)
	return {
		"meta": meta,
		"index_row": index_row,
		"summary": summary,
		"sessions": sessions,
		"system_monitor": [],
		"goal": _redact_value(task_result.get("goal", {}), secrets),
		"oracle": _redact_value(oracle, secrets),
		"prompt": redact_secrets(prompt, secrets),
		"events": events,
	}


def _current_oracle_result(
	run_dir: Path, task_result: dict[str, Any]
) -> tuple[dict[str, Any], bool]:
	evaluations: list[tuple[str, str, dict[str, Any]]] = []
	for path in (run_dir / ORACLE_EVALUATIONS_DIR).glob(f"*/{EVALUATION_RECORD}"):
		record = _read_json_if_present(path)
		oracle = record.get("oracle_result")
		if isinstance(oracle, dict):
			evaluations.append((str(record.get("evaluated_at") or ""), str(path), oracle))
	if evaluations:
		return max(evaluations, key=lambda item: (item[0], item[1]))[2], True

	oracle = task_result.get("oracle_result")
	if isinstance(oracle, dict):
		return oracle, False
	return _read_json_if_present(run_dir / "oracle_result.json"), False


def parse_raw_trace(
	path: Path, *, secrets: Mapping[str, str] | None = None
) -> tuple[list[dict[str, Any]], dict[str, int]]:
	"""Shows an agent's output as plain text, for agents without a trace parser."""
	if not path.is_file():
		raise ValueError(f"runner log does not exist: {path}")

	secret_values = secrets or {}
	events: list[dict[str, Any]] = []
	lines: list[str] = []
	first_timestamp: str | None = None

	def flush() -> None:
		nonlocal first_timestamp
		if lines:
			events.append(
				{
					"type": "output",
					"ts": first_timestamp,
					"session_id": "default",
					"session_idx": 0,
					"parent_tool_use_id": None,
					"blocks": [
						{"type": "text", "text": redact_secrets("\n".join(lines), secret_values)}
					],
				}
			)
		lines.clear()
		first_timestamp = None

	for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
		line = raw_line
		match = _TIMESTAMP_PREFIX.match(line)
		if match:
			if first_timestamp is None:
				first_timestamp = match.group(1)
			line = line[match.end() :]
		lines.append(line)
		if len(lines) >= _RAW_CHUNK_LINES:
			flush()
	flush()
	return events, {}


def _trace_format(run_result: Mapping[str, Any]) -> str:
	recorded = run_result.get("trace_format")
	if isinstance(recorded, str) and recorded:
		return recorded
	return _LEGACY_TRACE_FORMATS.get(str(run_result.get("agent_kind", "")), "raw")


def _sessions(events: list[dict[str, Any]], fallback_model: str) -> list[dict[str, Any]]:
	"""Lists the sessions in the events by session index, with the details from each session's init
	event.

	A session without an init event keeps fallback_model and empty details. With no events the list
	holds one empty session, so the summary can read the first entry.
	"""
	sessions: dict[int, dict[str, Any]] = {}
	for event in events:
		session_idx = event.get("session_idx")
		if not isinstance(session_idx, int):
			continue
		session = sessions.setdefault(
			session_idx,
			{
				"session_idx": session_idx,
				"session_id": event.get("session_id"),
				"ts_start": event.get("ts"),
				"model": fallback_model,
				"cwd": None,
				"permission_mode": None,
				"tools": [],
				"slash_commands": [],
				"agents": [],
				"skills": [],
			},
		)
		if event.get("type") != "system" or event.get("subtype") != "init":
			continue
		raw = event.get("raw")
		if not isinstance(raw, dict):
			continue
		session.update(
			model=raw.get("model") or fallback_model,
			cwd=raw.get("cwd"),
			permission_mode=raw.get("permissionMode") or raw.get("permission_mode"),
			tools=raw.get("tools") if isinstance(raw.get("tools"), list) else [],
			slash_commands=(
				raw.get("slash_commands") if isinstance(raw.get("slash_commands"), list) else []
			),
			agents=raw.get("agents") if isinstance(raw.get("agents"), list) else [],
			skills=raw.get("skills") if isinstance(raw.get("skills"), list) else [],
		)
	return [sessions[index] for index in sorted(sessions)] or [
		{
			"session_idx": 0,
			"session_id": None,
			"ts_start": None,
			"model": fallback_model,
			"cwd": None,
			"permission_mode": None,
			"tools": [],
			"slash_commands": [],
			"agents": [],
			"skills": [],
		}
	]


def _claude_init(events: list[dict[str, Any]]) -> dict[str, Any]:
	for event in events:
		if event.get("type") == "system" and event.get("subtype") == "init":
			raw = event.get("raw")
			if isinstance(raw, dict):
				return raw
	return {}


def _update_index(path: Path, index_row: dict[str, Any]) -> None:
	index = _read_json_if_present(path)
	runs_value = index.get("runs")
	runs: list[dict[str, Any]] = (
		[run for run in runs_value if isinstance(run, dict)] if isinstance(runs_value, list) else []
	)
	runs = [run for run in runs if run.get("run_id") != index_row["run_id"]]
	runs.append(index_row)
	runs.sort(key=lambda run: str(run.get("started_at") or ""), reverse=True)
	path.write_text(
		json.dumps(
			{
				"runs": runs,
				"prompt_profiles": sorted(
					{str(run["prompt_profile"]) for run in runs if run.get("prompt_profile")}
				),
				"cases": sorted({str(run["case_id"]) for run in runs if run.get("case_id")}),
				"build_ts": runs[0].get("started_at") if runs else None,
			},
			indent=2,
		),
		encoding="utf-8",
	)


def _copy_assets(output_dir: Path) -> None:
	asset_root = files("trace_viewer").joinpath("assets")
	for name in ("index.html", "run.html", "config.js"):
		with asset_root.joinpath(name).open("rb") as source:
			with (output_dir / name).open("wb") as target:
				shutil.copyfileobj(source, target)
	output_assets = output_dir / "assets"
	output_assets.mkdir(exist_ok=True)
	for name in (
		"catalog.js",
		"index.js",
		"run.js",
		"theme.js",
		"tooltip.js",
		"styles.css",
	):
		with asset_root.joinpath(name).open("rb") as source:
			with (output_assets / name).open("wb") as target:
				shutil.copyfileobj(source, target)


def _read_last_jsonl(path: Path) -> dict[str, Any]:
	if not path.is_file():
		raise ValueError(f"run result does not exist: {path}")
	lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
	if not lines:
		raise ValueError(f"run result is empty: {path}")
	value = json.loads(lines[-1])
	if not isinstance(value, dict):
		raise ValueError(f"run result must contain a JSON object: {path}")
	return value


def _read_json(path: Path) -> dict[str, Any]:
	if not path.is_file():
		raise ValueError(f"task result does not exist: {path}")
	return _read_json_if_present(path)


def _read_json_if_present(path: Path) -> dict[str, Any]:
	if not path.is_file():
		return {}
	value = json.loads(path.read_text(encoding="utf-8"))
	return value if isinstance(value, dict) else {}


def _safe_run_id(value: str) -> str:
	return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")


def environment_secrets() -> dict[str, str]:
	"""Host variables that look like API keys or tokens, by name."""
	return {
		name: value
		for name, value in os.environ.items()
		if len(value) >= 8 and any(token in name.upper() for token in ("KEY", "TOKEN", "SECRET"))
	}


def redact_secrets(text: str, secrets: Mapping[str, str]) -> str:
	"""Replaces each secret value with [REDACTED:<NAME>], longest value first."""
	for name, value in sorted(secrets.items(), key=lambda pair: len(pair[1]), reverse=True):
		text = text.replace(value, f"[REDACTED:{name}]")
	return text


def _redact_value(value: Any, secrets: Mapping[str, str]) -> Any:
	if isinstance(value, str):
		return redact_secrets(value, secrets)
	if isinstance(value, list):
		return [_redact_value(item, secrets) for item in value]
	if isinstance(value, dict):
		return {key: _redact_value(item, secrets) for key, item in value.items()}
	return value
