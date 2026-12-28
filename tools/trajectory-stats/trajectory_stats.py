#!/usr/bin/env python3
"""Prints statistics of agent trajectories as CSV, one row per run.

	uv run python tools/trajectory-stats/trajectory_stats.py RUN_DIR [RUN_DIR ...]

A run directory holds runner_output.log, as Cupola writes it. The trace is read with
trajectory_view, so the traces of Claude Code, Codex, DSH (DeepSeek) and ZCode (GLM) all work.
Every number is counted from the trace's steps, since each agent reports its own numbers in its
own way. Claude Code's turns count more than its model replies, Codex's turns are its messages to
the user, and DSH's are the user's prompts. The model replies of Claude Code, DSH and ZCode are
counted from the reply ids in their traces. A Codex trace has none, so its replies are counted
from the order of its steps, which can be off by a few.

Each row starts with the agent, the run and the task. The run is the time the run started, as in
the name of a run directory that Cupola writes.

Each comma in a value, such as one in a run path, prints as a semicolon, so no cell holds a comma
and the output needs no CSV quoting. A missing value prints as a dash.
"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trajectory-view"))

import trajectory_view as tv  # noqa: E402

RUNNER_LOG = "runner_output.log"
# Cupola names a trace by its format, and each format belongs to one agent.
AGENT_OF_TRACE_FORMAT = {
	"claude_code": "claude",
	"codex": "codex",
	"dsh": "deepseek",
	"zcode": "zcode",
}
MODEL_STEPS = ("call", "text", "thinking")
# Each agent names its tools in its own way, so each name belongs to one tool type, such as shell
# for Bash, shell and bash.
TOOL_NAMES_BY_TYPE = {
	"shell": ("bash", "shell", "exec_command", "local_shell"),
	"read": ("read", "read_file", "view", "notebookread", "read_image"),
	"edit": (
		"edit",
		"multiedit",
		"write",
		"apply_patch",
		"notebookedit",
		"file_change",
		"str_replace",
	),
	"search": ("grep", "glob", "ls", "list_dir", "search", "find"),
	"web": ("websearch", "webfetch", "web_search", "web_fetch", "fetch", "webreader"),
}
TOOL_TYPE_OF_NAME = {
	name: tool_type for tool_type, names in TOOL_NAMES_BY_TYPE.items() for name in names
}
TOOL_TYPES = (*TOOL_NAMES_BY_TYPE, "other")


def tool_type(tool_name):
	"""Returns the type of a tool name, such as shell for Bash, shell and bash."""
	return TOOL_TYPE_OF_NAME.get(str(tool_name or "").lower(), "other")


def trace_of(run_dir):
	"""Returns the trace's format and its steps, as trajectory_view reads them."""
	lines = tv.read_lines(run_dir / RUNNER_LOG)
	fmt = tv.recorded_format(run_dir) or tv.trace_format(lines)
	return fmt, tv.steps(lines, fmt)


def reply_id(step):
	"""Returns the id of the model reply a step belongs to, or None when the trace has none.

	Claude Code and ZCode give each reply a message id, and DSH numbers each model request.
	"""
	return step["meta"].get("reply") or step["meta"].get("message")


def first_line(step):
	"""Returns the trace line a step starts on, or None."""
	return step["lines"][0][0] if step["lines"] else None


def result_line(step):
	"""Returns the trace line of a call's result, or None when the trace holds no result."""
	return step["lines"][-1][0] if step["type"] == "call" and len(step["lines"]) > 1 else None


def model_replies(steps):
	"""Returns the number of model replies in the steps.

	A reply is the text, thinking and tool calls the model writes before it reads a tool result.
	When every model step has a reply id, the replies are the distinct ids. Codex gives no id, so
	there a reply starts when the model writes text or thinks after a call, or makes a call after
	the result of the call before it. Calls that one reply makes together count as one reply. The
	order of the lines decides, since a Codex command that goes on in the background logs its
	result only when it exits, long after the model went on.
	"""
	model_steps = [step for step in steps if step["type"] in MODEL_STEPS]
	ids = [reply_id(step) for step in model_steps]
	if model_steps and all(ids):
		return len(set(ids))
	replies, previous_type, last_result_line = 0, None, None
	for step in model_steps:
		after_call = previous_type == "call"
		starts_reply = (
			replies == 0
			or (after_call and step["type"] != "call")
			or (
				after_call
				and last_result_line is not None
				and (first_line(step) or 0) > last_result_line
			)
		)
		if starts_reply:
			replies += 1
			last_result_line = None
		if step["type"] == "call" and result_line(step) is not None:
			last_result_line = max(last_result_line or 0, result_line(step))
		previous_type = step["type"]
	return replies


def last_json_row(path):
	"""Returns the last row of a JSON lines file as a dict, or an empty dict."""
	try:
		rows = path.read_text(encoding="utf-8").splitlines()
		row = json.loads(rows[-1]) if rows else {}
	except (OSError, ValueError):
		return {}
	return row if isinstance(row, dict) else {}


def json_file(path):
	"""Returns a JSON file's object as a dict, or an empty dict."""
	try:
		value = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return {}
	return value if isinstance(value, dict) else {}


def start_time(value):
	"""Returns a recorded start time as 2026-12-22_18-13-51, or None."""
	try:
		started = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
	except ValueError:
		return None
	return started.strftime("%Y-%m-%d_%H-%M-%S")


def run_labels(run_dir, trace_format):
	"""Returns the agent, run and task of a run directory.

	The run is the start time that the run recorded. Without one, it is the name of the directory,
	which in the trajectories repository is <task>/<agent>/<number>/run.
	"""
	run_dir = run_dir.resolve()
	result = last_json_row(run_dir / "result.jsonl")
	metadata = json_file(run_dir / "run_metadata.json")
	in_trajectories_repo = run_dir.name == "run"
	run = start_time(metadata.get("started_at") or result.get("started_at"))
	run = run or (run_dir.parent.name if in_trajectories_repo else run_dir.name)
	task = result.get("id") or metadata.get("task") or metadata.get("case")
	task = task or (run_dir.parents[2].name if in_trajectories_repo else run_dir.parent.name)
	return {
		"agent": AGENT_OF_TRACE_FORMAT.get(trace_format, trace_format),
		"run": run,
		"task": task,
	}


def run_stats(run_dir):
	"""Returns the statistics of one run as a dict."""
	fmt, steps = trace_of(run_dir)
	calls = [step for step in steps if step["type"] == "call"]
	calls_per_type = Counter(tool_type(step["tool"]) for step in calls)
	return {
		**run_labels(run_dir, fmt),
		"model_replies": model_replies(steps),
		"tool_calls": len(calls),
		**{f"calls_{tool_type}": calls_per_type[tool_type] for tool_type in TOOL_TYPES},
	}


def run_dir_of(path):
	"""Returns the run directory for a path, which may also be the directory above run/."""
	path = Path(path)
	if (path / RUNNER_LOG).is_file():
		return path
	if (path / "run" / RUNNER_LOG).is_file():
		return path / "run"
	raise SystemExit(f"no {RUNNER_LOG} in {path} or {path / 'run'}")


def csv_cell(value):
	"""Returns a value as one CSV cell, with each comma in it replaced by a semicolon.

	A missing value is a dash.
	"""
	if value is None:
		return "-"
	return str(value).replace(",", ";")


def csv_lines(rows):
	"""Returns the rows as CSV lines, a header line and then one line per row."""
	columns = list(rows[0])
	return [",".join(columns)] + [",".join(csv_cell(row[key]) for key in columns) for row in rows]


def main(argv=None):
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument(
		"runs", nargs="+", help="run directories, or the directories that hold run/"
	)
	args = parser.parse_args(argv)
	print("\n".join(csv_lines([run_stats(run_dir_of(path)) for path in args.runs])))


if __name__ == "__main__":
	main()
