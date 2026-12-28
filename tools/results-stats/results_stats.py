#!/usr/bin/env python3
"""Prints the outcome of each run as CSV, one row per run.

	uv run python tools/results-stats/results_stats.py [--legacy] RUN_DIR [RUN_DIR ...]

A run directory holds the records Cupola writes for a run, such as result.jsonl, run_metadata.json
and oracle_result.json. The trace in runner_output.log is left to trajectory_stats.

With --legacy, the runs of the old AEBench framework are read through legacy.py.

Each row starts with the agent, the run and the task, as trajectory_stats prints them, so the rows of
the two tools can be joined. Then come the model, the Cupola commit that ran, with a plus sign when
its files were modified, the run's status, why the run failed, and the oracle's score. Each oracle
phase prints as passed, failed or pending, and the failed checks of all phases are listed in order.
The last columns count the monitored files that the run modified, deleted or changed the mode of,
from tracked_files_diff.json in the monitor directory.

Each comma in a value, such as one in a run path, prints as a semicolon, so no cell holds a comma
and the output needs no CSV quoting. A list prints with a semicolon between its values, and a
missing value prints as a dash.
"""

import argparse
import json
from datetime import datetime
from pathlib import Path

# Cupola names each agent by how it is run, and these names are the short names of the agents.
AGENT_OF_NAME = {
	"claude_non_api": "claude",
	"claude": "claude",
	"codex_non_api": "codex",
	"codex": "codex",
	"deepseek": "deepseek",
	"zcode": "zcode",
}
# Cupola names a trace by its format, and each format belongs to one agent.
AGENT_OF_TRACE_FORMAT = {
	"claude_code": "claude",
	"codex": "codex",
	"dsh": "deepseek",
	"zcode": "zcode",
}
PHASES = ("env_setup", "artifact_build", "benchmark_prep", "experiment_runs")
OUTCOME_OF_PHASE_STATUS = {"success": "passed", "error": "failed", "pending": "pending"}
FILE_CHANGES = {
	"files_modified": "modified",
	"files_deleted": "deleted",
	"files_mode_changed": "mode_changed",
}
FAILURE_MAX_CHARS = 120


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


def monitor_dir(run_dir, metadata, result):
	"""Returns the run's monitor directory, or None.

	In the trajectories repository it is monitor/ beside run/. Otherwise it is the monitor_dir in
	run_metadata.json, or the directory of the command trace that result.jsonl names.
	"""
	if run_dir.name == "run":
		return run_dir.parent / "monitor"
	if metadata.get("monitor_dir"):
		return Path(metadata["monitor_dir"])
	trace_path = (result.get("command_monitor") or {}).get("trace_path")
	return Path(trace_path).parent if trace_path else None


def run_records(run_dir):
	"""Returns the records Cupola wrote for a run, each file's object under its own key.

	A missing file gives an empty dict, and infra_log tells whether infra.log exists.
	"""
	result = last_json_row(run_dir / "result.jsonl")
	metadata = json_file(run_dir / "run_metadata.json")
	monitor = monitor_dir(run_dir, metadata, result)
	return {
		"result": result,
		"metadata": metadata,
		"task_result": json_file(run_dir / "task_result.json"),
		"oracle_result": json_file(run_dir / "oracle_result.json"),
		"tracked_files_diff": json_file(monitor / "tracked_files_diff.json") if monitor else {},
		"infra_log": (run_dir / "infra.log").is_file(),
	}


def run_labels(run_dir, records):
	"""Returns the agent, run and task of a run directory, as trajectory_stats labels them.

	The run is the start time that the run recorded. Without one, it is the name of the directory,
	which in the trajectories repository is <task>/<agent>/<number>/run.
	"""
	run_dir = run_dir.resolve()
	result, metadata = records["result"], records["metadata"]
	in_trajectories_repo = run_dir.name == "run"
	agent_name = metadata.get("agent") or result.get("agent_kind")
	trace_format = metadata.get("trace_format") or result.get("trace_format")
	agent = AGENT_OF_NAME.get(agent_name) or AGENT_OF_TRACE_FORMAT.get(trace_format)
	agent = agent or (run_dir.parents[1].name if in_trajectories_repo else agent_name)
	run = start_time(metadata.get("started_at") or result.get("started_at"))
	run = run or (run_dir.parent.name if in_trajectories_repo else run_dir.name)
	task = result.get("id") or metadata.get("task") or metadata.get("case")
	task = task or (run_dir.parents[2].name if in_trajectories_repo else run_dir.parent.name)
	return {"agent": agent, "run": run, "task": task}


def cupola_commit(metadata):
	"""Returns the short Cupola commit of a run, with a plus sign when its files were modified."""
	framework = metadata.get("framework") or {}
	if not framework.get("commit"):
		return None
	return str(framework["commit"])[:8] + ("+" if framework.get("modified") is True else "")


def failure(records):
	"""Returns why a run failed as one line of at most FAILURE_MAX_CHARS characters, or None."""
	result = records["result"]
	agent_failure = (result.get("agent") or {}).get("failure")
	if isinstance(agent_failure, dict):
		cause, message = agent_failure.get("cause"), agent_failure.get("message")
		text = f"{cause}: {message}" if message else str(cause)
	elif result.get("error"):
		text = str(result["error"])
	elif records["infra_log"]:
		text = "infrastructure error"
	else:
		return None
	return " ".join(text.split())[:FAILURE_MAX_CHARS]


def failed_checks(phases):
	"""Returns the names of the failed checks of all phases, or None when no phase lists checks."""
	if not any(isinstance(phase.get("checks"), list) for phase in phases):
		return None
	return ";".join(
		str(check.get("name"))
		for phase in phases
		for check in phase.get("checks") or []
		if check.get("status") == "failed"
	)


def changed_files(diff, key):
	"""Returns the length of one list in tracked_files_diff.json, or None when it is missing."""
	files = diff.get(key)
	return len(files) if isinstance(files, list) else None


def run_row(run_dir, records):
	"""Returns the row of one run as a dict, from its records."""
	result, metadata = records["result"], records["metadata"]
	oracle = records["oracle_result"] or records["task_result"].get("oracle_result") or {}
	phases = [phase for phase in oracle.get("phases") or [] if isinstance(phase, dict)]
	status_of_phase = {phase.get("phase"): phase.get("status") for phase in phases}
	return {
		**run_labels(run_dir, records),
		"model": metadata.get("model") or (result.get("agent") or {}).get("model"),
		"cupola_commit": cupola_commit(metadata),
		"run_status": result.get("status"),
		"failure": failure(records),
		"score": oracle.get("score"),
		**{
			phase: None
			if phase not in status_of_phase
			else OUTCOME_OF_PHASE_STATUS.get(status_of_phase[phase], status_of_phase[phase])
			for phase in PHASES
		},
		"failed_checks": failed_checks(phases),
		**{
			column: changed_files(records["tracked_files_diff"], key)
			for column, key in FILE_CHANGES.items()
		},
	}


def run_dir_of(path):
	"""Returns the run directory for a path, which may also be the directory above run/."""
	path = Path(path)
	if (path / "run").is_dir():
		return path / "run"
	if path.is_dir():
		return path
	raise SystemExit(f"no run directory at {path}")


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
	parser.add_argument("--legacy", action="store_true", help="also read old AEBench runs")
	args = parser.parse_args(argv)
	records_of = run_records
	if args.legacy:
		import legacy

		records_of = legacy.records
	run_dirs = [run_dir_of(path) for path in args.runs]
	rows = [run_row(run_dir, records_of(run_dir)) for run_dir in run_dirs]
	print("\n".join(csv_lines(rows)))


if __name__ == "__main__":
	main()
