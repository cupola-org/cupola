#!/usr/bin/env python3
"""Prints statistics of agent trajectories as CSV, one row per run.

	uv run python tools/trajectory-stats/trajectory_stats.py RUN_DIR [RUN_DIR ...]

A run directory holds runner_output.log, as Cupola writes it. The trace is read with
trajectory_view, so the traces of Claude Code, Codex, DSH (DeepSeek) and ZCode (GLM) all work.
Every number is counted from the trace's steps, since each agent reports its own numbers in its
own way. Claude Code's turns count more than its model replies, Codex's turns are its messages to
the user, and DSH's are the user's prompts.

Each comma in a value, such as one in a run path, prints as a semicolon, so no cell holds a comma
and the output needs no CSV quoting. A missing value prints as a dash.
"""

import argparse
import json
import sys
from collections import Counter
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
	"plan": ("todowrite", "todo_write", "update_plan", "todo", "taskcreate", "taskupdate"),
	# Tools that start, read, wait on or stop a command running in the background.
	"background": (
		"bashoutput",
		"killshell",
		"taskoutput",
		"taskstop",
		"monitor",
		"schedulewakeup",
		"job_output",
		"job_list",
		"job_kill",
	),
	"subagent": ("task", "agent"),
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
	"""Returns the number of model replies in the steps, and how they were counted.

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
		return len(set(ids)), "reply ids"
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
	return replies, "step order"


def recorded_task(run_dir):
	"""Returns the task id that the run recorded in result.jsonl or run_metadata.json, or None."""
	try:
		rows = (run_dir / "result.jsonl").read_text(encoding="utf-8").splitlines()
		task = json.loads(rows[-1]).get("id") if rows else None
		if not task:
			metadata = json.loads((run_dir / "run_metadata.json").read_text(encoding="utf-8"))
			task = metadata.get("task") or metadata.get("case")
	except (OSError, ValueError, AttributeError):
		return None
	return task if isinstance(task, str) and task else None


def run_labels(run_dir, trace_format):
	"""Returns the task, agent and run of a run directory.

	In the trajectories repository a run is <task>/<agent>/<number>/run, so the run is its number.
	A run directory that Cupola wrote is <task>/<start time>, so the run is its start time.
	"""
	run_dir = run_dir.resolve()
	in_trajectories_repo = run_dir.name == "run"
	run = run_dir.parent.name if in_trajectories_repo else run_dir.name
	task_in_path = run_dir.parents[2].name if in_trajectories_repo else run_dir.parent.name
	agent = AGENT_OF_TRACE_FORMAT.get(trace_format, trace_format)
	return {"task": recorded_task(run_dir) or task_in_path, "agent": agent, "run": run}


def run_stats(run_dir):
	"""Returns the statistics of one run as a dict."""
	fmt, steps = trace_of(run_dir)
	calls = [step for step in steps if step["type"] == "call"]
	calls_per_type = Counter(tool_type(step["tool"]) for step in calls)
	replies, replies_counted_by = model_replies(steps)
	return {
		**run_labels(run_dir, fmt),
		"model_replies": replies,
		"replies_counted_by": replies_counted_by,
		"tool_calls": len(calls),
		**{f"calls_{tool_type}": calls_per_type[tool_type] for tool_type in TOOL_TYPES},
		"tools_by_name": dict(Counter(str(step["tool"]) for step in calls).most_common()),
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

	A missing value is a dash, and the calls per tool name read as Bash:12;Read:3.
	"""
	if value is None:
		return "-"
	if isinstance(value, dict):
		value = ";".join(f"{name}:{count}" for name, count in value.items())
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
