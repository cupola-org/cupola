"""Prints a short, readable line per agent event of a run, live."""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import socket
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from constants import RUN_METADATA_BASENAME
from utils import process_start

from .exporter import (
	RUN_RESULT,
	RUNNER_LOG,
	TASK_RESULT,
	_read_json_if_present,
	_read_last_jsonl,
	_trace_format,
	environment_secrets,
	redact_secrets,
	split_trace_line,
	trace_reader,
)

_SHELL_WRAPPER = re.compile(r"^/bin/(?:ba)?sh -lc (['\"])(.*)\1$", re.DOTALL)
_INPUT_KEYS = ("command", "file_path", "path", "pattern", "url", "description", "prompt")
# JSON lines a live run may start with before its format shows.
_DETECT_LINES = 20
Show = Callable[[str | None, str, Any], None]


def follow_latest(
	runs_dir: Path,
	*,
	poll_seconds: float = 0.5,
	show: Show | None = None,
	stop: Callable[[], bool] = lambda: False,
	chosen: Callable[[], Path | None] = lambda: None,
) -> None:
	"""Follows the newest run under runs_dir, and each run started after it.

	A run that finished before this started is not replayed, nor is one whose process is gone. A
	newer run takes over from one that is still going, so a run that died without a result does not
	hold the view. Without show, events
	are printed. With it, each run's name comes as a run event. Following ends when stop returns
	True.

	Args:
		chosen: Returns a run to follow in place of the newest one, or None. A chosen run is shown
			from its start, also when it has finished.
	"""
	if show is None:
		print(f"Waiting for a run under {runs_dir}", file=sys.stderr, flush=True)
	followed: Path | None = None

	def wanted() -> Path | None:
		return chosen() or _newest_run(runs_dir)

	while not stop():
		picked = chosen()
		run = picked or _newest_run(runs_dir)
		if run is None or run == followed or (picked is None and _ended(run)):
			time.sleep(poll_seconds)
			continue
		followed = run
		name = f"{run.parent.name}/{run.name}"
		if show is None:
			print(f"=== {name}", flush=True)
		else:
			show(None, "run", name)
		follow_trace(
			run,
			poll_seconds=poll_seconds,
			stop=lambda: stop() or wanted() != run or run_alive(run) is False,
			show=show,
		)


def run_alive(run_dir: Path) -> bool | None:
	"""Returns whether the process that runs the run is still going.

	The run metadata names the process. Returns None when it names none, as for runs from before
	processes were recorded, or when the process ran on another host.
	"""
	try:
		metadata = json.loads((run_dir / RUN_METADATA_BASENAME).read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return None
	pid = metadata.get("pid") if isinstance(metadata, dict) else None
	if not isinstance(pid, int) or metadata.get("host") != socket.gethostname():
		return None
	if Path("/proc").is_dir():
		started = metadata.get("pid_started")
		return started is not None and process_start(pid) == started
	try:
		os.kill(pid, 0)
	except ProcessLookupError:
		return False
	except PermissionError:
		pass
	return True


def _ended(run_dir: Path) -> bool:
	return (run_dir / TASK_RESULT).is_file() or run_alive(run_dir) is False


def _newest_run(runs_dir: Path) -> Path | None:
	# Run directories are named by their start time, so the newest sorts last.
	logs = runs_dir.glob(f"*/*/{RUNNER_LOG}")
	return max((log.parent for log in logs), key=lambda run: run.name, default=None)


def follow_trace(
	run_dir: Path,
	*,
	poll_seconds: float = 0.5,
	stop: Callable[[], bool] | None = None,
	show: Show | None = None,
) -> None:
	"""Prints the run's agent log, then follows it until task_result.json appears.

	Args:
		run_dir: The run's directory.
		poll_seconds: How long to wait for new output.
		stop: Checked while waiting. Following ends when it returns True.
		show: Called with each event's timestamp, label and summary, and replaces printing a line
			cut to the terminal width.
	"""
	run_dir = run_dir.expanduser()
	log_path = run_dir / RUNNER_LOG
	if not log_path.is_file() and show is None:
		print(f"Waiting for {log_path}", file=sys.stderr, flush=True)
	while not log_path.is_file():
		if stop is not None and stop():
			return
		time.sleep(poll_seconds)
	secrets = environment_secrets()
	show = show or _printer(shutil.get_terminal_size((120, 24)).columns)
	lines = _tail_lines(run_dir, poll_seconds, stop or (lambda: False))
	trace_format, first = _trace_format_of(run_dir, lines, show, secrets)
	reader = trace_reader(trace_format, live=True)
	source = _echo_plain_lines(itertools.chain(first, lines), show, secrets, every=reader is None)
	if reader is None:
		for _ in source:
			pass
		return
	for event in reader(source, secrets, {}):
		for label, summary in _event_parts(event):
			show(event.get("ts"), label, summary)


def _printer(width: int) -> Show:
	def show(timestamp: str | None, label: str, summary: Any) -> None:
		clock = timestamp[11:19] if timestamp else ""
		print(f"{clock:<8}  {label:<6} {' '.join(str(summary).split())}"[:width], flush=True)

	return show


def _tail_lines(run_dir: Path, poll_seconds: float, stop: Callable[[], bool]) -> Iterator[str]:
	"""Yields the log's lines as they are written, until task_result.json appears."""
	pending = ""
	with (run_dir / RUNNER_LOG).open(encoding="utf-8", errors="replace") as handle:
		while True:
			# Checked before reading so the last lines are never missed.
			finished = (run_dir / TASK_RESULT).is_file()
			chunk = handle.read()
			*lines, pending = (pending + chunk).split("\n")
			yield from lines + ([pending] if finished and pending else [])
			if finished:
				return
			if not chunk:
				if stop():
					return
				time.sleep(poll_seconds)


def _trace_format_of(
	run_dir: Path, lines: Iterator[str], show: Show, secrets: Mapping[str, str]
) -> tuple[str, list[str]]:
	"""Returns the run's trace format and the JSON lines read to find it.

	A run records its format in its run metadata before the agent starts, and in its result when it
	ends. A run without either is known by its first JSON events, and is read as raw if none of the
	first few is recognized.
	"""
	if (run_dir / RUN_RESULT).is_file():
		return _trace_format(_read_last_jsonl(run_dir / RUN_RESULT)), []
	if trace_format := _read_json_if_present(run_dir / RUN_METADATA_BASENAME).get("trace_format"):
		return str(trace_format), []
	read: list[str] = []
	for line in lines:
		timestamp, text, payload = split_trace_line(line)
		if payload is None:
			if text:
				show(timestamp, "out", redact_secrets(text, secrets))
			continue
		read.append(line)
		if trace_format := _detect_trace_format(payload):
			return trace_format, read
		if len(read) == _DETECT_LINES:
			break
	return "raw", read


def _detect_trace_format(payload: Mapping[str, Any]) -> str | None:
	event_type = str(payload.get("type") or "")
	# ZCode wraps every event's fields in a payload object.
	if isinstance(payload.get("payload"), dict):
		return "zcode"
	if event_type == "thread.started" or event_type.startswith("item."):
		return "codex"
	if event_type in {"system", "assistant", "user", "result"}:
		return "claude_code"
	if event_type in {"session", "status", "thinking", "text", "tool_call"}:
		return "dsh"
	return None


def _echo_plain_lines(
	lines: Iterable[str], show: Show, secrets: Mapping[str, str], *, every: bool
) -> Iterator[str]:
	"""Passes lines on, printing those that are not JSON, or all of them if every is set."""
	for line in lines:
		timestamp, text, payload = split_trace_line(line)
		if text and (every or payload is None):
			show(timestamp, "out", redact_secrets(text, secrets))
		yield line


def _event_parts(event: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
	if event["type"] == "codex_item":
		yield from _codex_parts(event)
		return
	if event["type"] == "result":
		reason = event.get("subtype") or event.get("stop_reason") or "finished"
		turns = event.get("num_turns")
		yield "done", f"{reason}, {turns} turns" if isinstance(turns, int) else reason
	for block in event.get("blocks", []):
		if block.get("type") == "text" and event["type"] == "assistant":
			yield "text", block.get("text")
		elif block.get("type") == "tool_use":
			tool_input = block.get("input") or {}
			key = next((key for key in _INPUT_KEYS if tool_input.get(key)), None)
			yield str(block.get("name")), tool_input[key] if key else json.dumps(tool_input)
		elif block.get("type") == "tool_result" and block.get("is_error"):
			yield "error", block.get("content")


def _codex_parts(event: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
	item = event.get("item", {})
	kind, started = item.get("type"), event.get("phase") == "started"
	if kind == "command_execution":
		command = str(item.get("command"))
		match = _SHELL_WRAPPER.match(command)
		command = match.group(2) if match else command
		if started:
			yield "shell", command
		elif item.get("exit_code") not in (0, None):
			yield "error", f"exit {item['exit_code']}: {command}"
	elif kind == "agent_message" and not started:
		yield "text", item.get("text")
	elif kind == "file_change" and not started:
		yield "edit", ", ".join(str(change.get("path")) for change in item.get("changes", []))
