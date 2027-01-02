"""Tests that cupola log prints files, lists directories and formats agent logs."""

import json
import os
from pathlib import Path

import pytest

from log_view import CONSOLE_OUTPUT_ENV, find_log, keep_console_output, recent_runs, show_log

_AGENT_LOG = (
	'[2026-11-21T09:11:50Z] {"type":"assistant","session_id":"s1","message":{"content":['
	'{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"ls -la"}}]}}\n'
)


def test_a_file_is_printed_and_a_directory_listed(
	tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	(tmp_path / "infra.log").write_text("one\ntwo\n", encoding="utf-8")
	(tmp_path / "monitor").mkdir()

	assert show_log(tmp_path / "infra.log") == 0
	assert show_log(tmp_path) == 0

	assert capsys.readouterr().out.splitlines() == [
		"one",
		"two",
		"      8B  infra.log",
		"      0B  monitor/",
	]


def test_the_agent_format_prints_one_line_per_event(
	tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	(tmp_path / "runner_output.log").write_text(_AGENT_LOG, encoding="utf-8")
	(tmp_path / "task_result.json").write_text("{}", encoding="utf-8")

	assert show_log(tmp_path / "runner_output.log", fmt="agent") == 0

	assert capsys.readouterr().out.splitlines() == ["09:11:50  Bash   ls -la"]


def test_a_missing_file_or_agent_log_is_reported(
	tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	assert show_log(tmp_path / "nope.log") == 1
	assert show_log(tmp_path, fmt="agent") == 1

	assert capsys.readouterr().err.count("no such file") == 2


def test_only_the_last_lines_are_printed_unless_lines_is_zero(
	tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	(tmp_path / "big.log").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")

	assert show_log(tmp_path / "big.log", lines=2) == 0
	assert show_log(tmp_path / "big.log", lines=0) == 0

	assert capsys.readouterr().out.splitlines() == [
		"... 2 earlier lines not shown (--lines 0 shows all)",
		"three",
		"four",
		"one",
		"two",
		"three",
		"four",
	]


def test_a_bare_name_is_found_in_the_newest_run_or_its_monitor_directory(tmp_path: Path) -> None:
	runs, monitor = tmp_path / "runs", tmp_path / "monitor"
	old, new = runs / "task_b" / "2026-01-01_00-00", runs / "task_a" / "2026-02-01_00-00"
	for folder in (old, new, monitor):
		folder.mkdir(parents=True)
		(folder / "infra.log").write_text("", encoding="utf-8")
	(monitor / "commands.jsonl").write_text("", encoding="utf-8")
	trace = {"runtime_result": {"command_monitor": {"trace_path": str(monitor / "commands.jsonl")}}}
	(new / "task_result.json").write_text(json.dumps(trace), encoding="utf-8")

	assert find_log("", runs) == new
	assert find_log("infra.log", runs) == new / "infra.log"
	assert find_log("commands.jsonl", runs) == monitor / "commands.jsonl"
	assert find_log(str(old / "infra.log"), runs) == old / "infra.log"
	assert find_log("nope.log", runs) == Path("nope.log")


def test_a_live_runs_monitor_files_are_found_from_its_run_metadata(tmp_path: Path) -> None:
	# A live run has its run metadata but no task_result.json yet.
	runs, monitor = tmp_path / "runs", tmp_path / "monitor"
	run = runs / "task_a" / "2026-02-01_00-00"
	run.mkdir(parents=True)
	monitor.mkdir()
	(monitor / "commands.jsonl").write_text("", encoding="utf-8")
	(run / "run_metadata.json").write_text(
		json.dumps({"monitor_dir": str(monitor)}), encoding="utf-8"
	)

	assert find_log("commands.jsonl", runs) == monitor / "commands.jsonl"


def test_recent_runs_lists_the_newest_first_of_every_task_or_of_one(tmp_path: Path) -> None:
	runs = tmp_path / "runs"
	names = ["task_a/2026-01-01_00-00", "task_b/2026-02-01_00-00", "task_a/2026-03-01_00-00"]
	for name in names:
		(runs / name).mkdir(parents=True)
	(runs / "task_a" / "monitor").mkdir()

	assert recent_runs(runs) == [runs / names[2], runs / names[1], runs / names[0]]
	assert recent_runs(runs, "task_a") == [runs / names[2], runs / names[0]]
	assert recent_runs(runs, limit=1) == [runs / names[2]]
	assert recent_runs(runs, "task_c") == []


def test_a_bare_name_is_found_in_a_given_run(tmp_path: Path) -> None:
	runs = tmp_path / "runs"
	old, new = runs / "task_a" / "2026-01-01_00-00", runs / "task_a" / "2026-02-01_00-00"
	for folder in (old, new):
		folder.mkdir(parents=True)
		(folder / "infra.log").write_text("", encoding="utf-8")

	assert find_log("infra.log", runs, old) == old / "infra.log"
	assert find_log("", runs, old) == old


def test_the_consoles_output_file_is_moved_into_the_run_directory(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	run = tmp_path / "run"
	run.mkdir()
	keep_console_output(run)
	assert not list(run.iterdir())

	source = tmp_path / "session.log"
	source.write_text("Output: run\n")
	monkeypatch.setenv(CONSOLE_OUTPUT_ENV, str(source))
	with source.open("a") as still_writing:
		keep_console_output(run)
		still_writing.write("later\n")
	assert (run / "console_output.log").read_text() == "Output: run\nlater\n"
	assert not source.exists()
	# Commands the run starts do not move the file again.
	assert CONSOLE_OUTPUT_ENV not in os.environ
