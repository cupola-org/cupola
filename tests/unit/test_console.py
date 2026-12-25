from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from textual.pilot import Pilot

import console
from cli import cli_main
from project_config import load_project_config

Script = Callable[[console.CupolaConsole, Pilot[int]], Awaitable[None]]


def _drive(tmp_path: Path, script: Script, size: tuple[int, int] = (100, 24)) -> None:
	async def run() -> None:
		app = console.CupolaConsole(tmp_path / "session", tmp_path / "runs")
		async with app.run_test(size=size) as pilot:
			await script(app, pilot)

	asyncio.run(run())


def _timeline(app: console.CupolaConsole) -> str:
	return "\n".join(line.text.rstrip() for line in app.query_one(console.RichLog).lines)


async def _until(pilot: Pilot[int], done: Callable[[], bool]) -> None:
	for _ in range(200):
		if done():
			return
		await pilot.pause(0.05)
	raise AssertionError("timed out")


async def _enter(app: console.CupolaConsole, pilot: Pilot[int], command: str) -> None:
	app.query_one(console.CommandLine).load_text(command)
	await pilot.press("enter")


def _fake_cli(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
	monkeypatch.setattr(console, "_CUPOLA", [sys.executable, "-c", code])


def test_shell_runs_a_typed_command_and_shows_its_output(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, "import sys; print('args', sys.argv[1:]); sys.exit(3)")

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _enter(app, pilot, "cupola task run 'my task'")
		# The command line is free again while the command runs.
		assert app.query_one(console.CommandLine).text == ""
		await _until(pilot, lambda: "[exit 3]" in _timeline(app))
		lines = _timeline(app).splitlines()
		# A leading cupola is dropped, and quotes group words as in a shell.
		assert lines[0].endswith("cupola   $ cupola task run 'my task'")
		assert lines[1].endswith("cupola   args ['task', 'run', 'my task']")
		assert lines[2].endswith("error    [exit 3]")

	_drive(tmp_path, script)


def test_shell_wraps_long_lines_instead_of_cutting_them(tmp_path: Path) -> None:
	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		app.show("2026-12-09T03:25:10Z", "text", "word " * 30)
		await pilot.pause()
		assert _timeline(app).count("word") == 30
		assert _timeline(app).splitlines()[0].startswith("03:25:10 text     word")

	_drive(tmp_path, script, size=(60, 24))


def test_shell_reports_a_line_it_cannot_split(tmp_path: Path) -> None:
	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _enter(app, pilot, "task run 'unclosed")
		await pilot.pause()
		assert "quotation" in _timeline(app)
		assert not app.running

	_drive(tmp_path, script)


def test_ctrl_c_interrupts_the_newest_command_and_quits_when_none_runs(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, "import time; print('started', flush=True); time.sleep(30)")

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _enter(app, pilot, "task run x")
		await _until(pilot, lambda: "started" in _timeline(app))
		await pilot.press("ctrl+c")
		await _until(pilot, lambda: not app.running)
		assert "Interrupt sent" in _timeline(app) and "[exit" in _timeline(app)
		# With nothing running, the first Ctrl-C only says how to quit.
		await pilot.press("ctrl+c")
		assert app.is_running and "Ctrl-C again" in _timeline(app)
		await pilot.press("ctrl+c")
		assert not app.is_running

	_drive(tmp_path, script)


def test_ctrl_q_asks_again_while_a_command_runs_then_stops_it_and_leaves_runs_going(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, "import time; time.sleep(30)")
	sent: list[int] = []
	monkeypatch.setattr(console.os, "killpg", lambda pid, _sig: sent.append(pid))

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _enter(app, pilot, "task run x")
		await _enter(app, pilot, "log --follow x")
		run, command = app.running
		try:
			await pilot.press("ctrl+q")
			assert app.is_running and "Ctrl-Q again" in _timeline(app)
			assert "1 command(s) running" in _timeline(app)
			await pilot.press("ctrl+q")
			assert not app.is_running
			assert sent == [command.pid]
			assert run.poll() is None
		finally:
			for process in (run, command):
				process.kill()
				process.wait()

	_drive(tmp_path, script)


def test_ctrl_q_quits_at_once_while_only_runs_go(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, "import time; time.sleep(30)")

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _enter(app, pilot, "task monitor x")
		process = app.running[0]
		try:
			await pilot.press("ctrl+q")
			assert not app.is_running
			assert process.poll() is None
		finally:
			process.kill()
			process.wait()

	_drive(tmp_path, script)


def test_the_terminal_names_the_runs_left_going_after_the_console_quits(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
	process = console.subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])

	def run(app: console.CupolaConsole) -> int:
		app.running.append(process)
		app.run_args[process.pid] = ["task", "run", "my task"]
		return 0

	monkeypatch.setattr(console.CupolaConsole, "run", run)
	try:
		assert console.launch_shell(tmp_path / "session", tmp_path / "runs") == 0
	finally:
		process.kill()
		process.wait()
	output = capsys.readouterr().out
	assert f"cupola task run 'my task' keeps going as process {process.pid}." in output
	assert "console_output.log" in output


# A stand-in for cupola task run. It records itself as cupola does, prints a line every tenth of a
# second, writes a result once the finish file appears, and ends without one when interrupted.
_FAKE_RUN = """
import json, os, socket, sys, time
from pathlib import Path
from log_view import keep_console_output
from utils import process_start

run = Path(os.environ["FAKE_RUN"])
run.mkdir(parents=True)
me = os.getpid()
host = socket.gethostname()
process = {"pid": me, "pid_started": process_start(me), "host": host, "agent": "fake"}
(run / "run_metadata.json").write_text(json.dumps(process))
print("Output:", run, flush=True)
keep_console_output(run)
(run / "runner_output.log").write_text("")
try:
	tick = 0
	while not (run / "finish").exists():
		# One write per line, so an interrupt between the parts of a print cannot split it.
		sys.stdout.write(f"tick {tick}\\n")
		sys.stdout.flush()
		tick += 1
		time.sleep(0.1)
except KeyboardInterrupt:
	print("Interrupted", flush=True)
	sys.exit(130)
finished = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
(run / "task_result.json").write_text(json.dumps({"status": "success", "finished_at": finished}))
"""


def _ticks(path: Path) -> int:
	return path.read_text().count("tick")


def test_a_run_keeps_going_after_the_console_quits_and_stop_stops_it(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, _FAKE_RUN)
	monkeypatch.setenv("PYTHONPATH", str(Path(console.__file__).parent))
	stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S_000000")
	run = tmp_path / "runs" / "task_x" / stamp
	monkeypatch.setenv("FAKE_RUN", str(run))
	started: list[console.subprocess.Popen[bytes]] = []

	async def first(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _enter(app, pilot, "task run x")
		started.extend(app.running)
		await _until(pilot, lambda: "tick 3" in _timeline(app))
		await pilot.press("ctrl+q")
		assert not app.is_running

	async def second(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		# The run's saved output is shown again, as it goes on.
		await _until(pilot, lambda: app.run_dir == run and "Output:" in _timeline(app))
		count = _timeline(app).count("tick")
		await _until(pilot, lambda: _timeline(app).count("tick") > count + 3)
		assert " · fake · running 00:0" in app.status()
		await _enter(app, pilot, "stop")
		await _until(pilot, lambda: console.run_alive(run) is False)
		await _until(pilot, lambda: "Interrupted" in _timeline(app))
		assert "Interrupt sent to the run" in _timeline(app)
		assert app.status().endswith("fake · ended without a result")
		await _enter(app, pilot, "stop")
		await pilot.pause()
		assert "The run in view is not going" in _timeline(app)

	try:
		_drive(tmp_path, first)
		(process,) = started
		assert process.poll() is None and console.run_alive(run) is True
		# The output went on into the run directory after the console quit.
		saved = run / "console_output.log"
		count = _ticks(saved)
		for _ in range(100):
			if _ticks(saved) > count:
				break
			time.sleep(0.05)
		assert _ticks(saved) > count
		assert not list((tmp_path / "session" / "output").iterdir())
		_drive(tmp_path, second)
		assert process.wait(timeout=10) == 130
		assert not (run / "task_result.json").exists()
		assert saved.read_text().splitlines()[-1] == "Interrupted"
	finally:
		for process in started:
			process.kill()
			process.wait()


def test_a_run_started_from_the_console_finishes_while_the_console_is_closed(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, _FAKE_RUN)
	monkeypatch.setenv("PYTHONPATH", str(Path(console.__file__).parent))
	run = tmp_path / "runs" / "task_x" / "2026-12-15_00-00-00_000000"
	monkeypatch.setenv("FAKE_RUN", str(run))
	started: list[console.subprocess.Popen[bytes]] = []

	async def first(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _enter(app, pilot, "task run x")
		started.extend(app.running)
		await _until(pilot, lambda: "tick 1" in _timeline(app))

	try:
		_drive(tmp_path, first)
		(run / "finish").touch()
		assert started[0].wait(timeout=10) == 0
		assert json.loads((run / "task_result.json").read_text())["status"] == "success"
		assert console.run_alive(run) is False
		assert (run / "console_output.log").read_text().startswith(f"Output: {run}\n")
	finally:
		for process in started:
			process.kill()
			process.wait()


def test_up_and_down_walk_the_saved_history(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, "pass")
	history = tmp_path / "session" / console.HISTORY
	history.parent.mkdir()
	history.write_text("agent list\n")

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		line = app.query_one(console.CommandLine)
		await _enter(app, pilot, "task validate x")
		await _enter(app, pilot, "task validate x")
		texts = []
		for key in ("up", "up", "up", "down", "down"):
			await pilot.press(key)
			texts.append(line.text)
		assert texts == ["task validate x", "agent list", "agent list", "task validate x", ""]
		await _until(pilot, lambda: not app.running)

	_drive(tmp_path, script)
	# A command typed twice in a row is kept once.
	assert history.read_text().splitlines() == ["agent list", "task validate x"]


def test_shell_shows_the_newest_runs_agent_events(tmp_path: Path) -> None:
	run_dir = tmp_path / "runs" / "task_x" / "2026-12-09_01-00-00_000000"

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await pilot.pause(0.1)
		run_dir.mkdir(parents=True)
		(run_dir / "runner_output.log").write_text(
			'[2026-10-23T02:38:46Z] {"type":"item.started","item":{"type":"command_execution",'
			'"command":"make","status":"in_progress"}}\n'
		)
		await _until(pilot, lambda: "make" in _timeline(app))
		assert _timeline(app).splitlines() == [
			"         run      task_x/2026-12-09_01-00-00_000000",
			"02:38:46 shell    make",
		]

	_drive(tmp_path, script)


def _finished_run(runs: Path, name: str, event: str, agent: str = "codex") -> Path:
	run = runs / name
	run.mkdir(parents=True)
	(run / "runner_output.log").write_text(
		f'[2026-10-23T02:38:46Z] {{"type":"item.started","item":{{"type":"command_execution",'
		f'"command":"{event}","status":"in_progress"}}}}\n'
	)
	(run / "run_metadata.json").write_text(json.dumps({"agent": agent}))
	finished = (console._started(run) or datetime.now(timezone.utc)) + timedelta(seconds=90)
	(run / "task_result.json").write_text(
		json.dumps({"status": "failure", "finished_at": finished.isoformat()})
	)
	(run / "infra.log").write_text("")
	return run


def test_runs_lists_the_newest_runs_and_use_shows_one_of_them(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_fake_cli(monkeypatch, "import sys; print('args', sys.argv[1:])")
	runs = tmp_path / "runs"
	old = _finished_run(runs, "task_a/2026-12-01_09-00-00_000000", "make old")
	_finished_run(runs, "task_b/2026-12-02_09-00-00_000000", "make other")
	new = runs / "task_a" / "2026-12-03_09-00-00_000000"
	new.mkdir(parents=True)
	(new / "runner_output.log").write_text("")

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		await _until(pilot, lambda: app.run_dir == new)
		await _enter(app, pilot, "runs")
		await pilot.pause()
		# The time and the label take the first 18 columns.
		listed = [line[18:] for line in _timeline(app).splitlines() if " cupola " in line]
		assert listed[0].startswith("*  1  task_a  2026-12-03 09:00                 running ")
		assert listed[1:3] == [
			"   2  task_b  2026-12-02 09:00  codex          failure after 01:30",
			"   3  task_a  2026-12-01 09:00  codex          failure after 01:30",
		]
		await _enter(app, pilot, "runs task_a")
		await _enter(app, pilot, "use 2")
		await _until(pilot, lambda: "make old" in _timeline(app))
		assert app.run_dir == old and app.chosen == old
		assert app.status() == ("task_a 2026-12-01 09:00 (chosen) · codex · failure after 01:30")
		# log looks up a bare name in the chosen run, and log alone shows the run's files.
		await _enter(app, pilot, "log --lines 5 infra.log")
		await _enter(app, pilot, "log")
		await _until(pilot, lambda: _timeline(app).count("[exit 0]") == 2)
		assert f"args ['log', '--lines', '5', '{old}/infra.log']" in _timeline(app)
		assert f"args ['log', '{old}']" in _timeline(app)
		# A run that starts afterwards ends the choice.
		newer = runs / "task_c" / "2026-12-04_09-00-00_000000"
		newer.mkdir(parents=True)
		(newer / "runner_output.log").write_text("")
		await _until(pilot, lambda: app.run_dir == newer)
		assert app.chosen is None and "(chosen)" not in app.status()
		await _enter(app, pilot, "use 9")
		await pilot.pause()
		assert "No run 9" in _timeline(app)

	_drive(tmp_path, script, size=(300, 40))


def test_status_line_counts_the_runs_commands_and_snapshots(tmp_path: Path) -> None:
	app = console.CupolaConsole(tmp_path, tmp_path / "runs")
	assert app.status().startswith("Waiting for a run under")
	started = datetime.now(timezone.utc) - timedelta(seconds=75)
	task_dir = tmp_path / "runs" / "task_x"
	monitor = task_dir / "monitor" / "f1c69d40"
	monitor.mkdir(parents=True)
	(monitor / "trace_meta.json").write_text("{}")
	# The monitor of an older run of the same task is not counted.
	(task_dir / "monitor" / "old").mkdir()
	(task_dir / "monitor" / "old" / "trace_meta.json").write_text("{}")
	os.utime(task_dir / "monitor" / "old" / "trace_meta.json", (0, 0))
	commands = monitor / "commands.jsonl"
	commands.write_text('{"event": "start"}\n{"event": "end"}\n{"event": "en')
	(monitor / "workdir_snapshots.jsonl").write_text("{}\n")
	app.task_command = ["task", "monitor", "aebench/task_x", "--agent", "claude"]
	app.run_dir = task_dir / started.strftime("%Y-%m-%d_%H-%M-%S_%f")

	assert app.status().startswith("task_x · claude · running 01:1")
	assert app.status().endswith("1 commands · 1 snapshots")
	with commands.open("a") as handle:
		handle.write('d"}\n')
	assert app.status().endswith("2 commands · 1 snapshots")
	(app.run_dir / "task_result.json").parent.mkdir()
	finished = (started + timedelta(minutes=14, seconds=29)).isoformat()
	(app.run_dir / "task_result.json").write_text(
		f'{{"status": "success", "finished_at": "{finished}"}}'
	)
	assert app.status() == ("task_x · claude · success after 14:29 · 2 commands · 1 snapshots")


def test_cli_console_opens_the_session_under_the_cache(monkeypatch: pytest.MonkeyPatch) -> None:
	opened: list[tuple[Path, Path]] = []
	monkeypatch.setattr(console, "launch_shell", lambda *dirs: opened.append(dirs) or 0)

	assert cli_main(["console"]) == 0
	state = load_project_config(Path.cwd())
	runs_dir = state.config.resolve_task_runs_dir(state.root)
	assert opened == [(Path("~/.cache/cupola/console").expanduser(), runs_dir)]


def test_page_keys_scroll_the_timeline_and_new_lines_do_not_pull_it_down(tmp_path: Path) -> None:
	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		timeline = app.query_one(console.RichLog)
		for n in range(100):
			app.show(None, "text", f"line {n}")
		await pilot.pause()
		bottom = timeline.scroll_y
		await pilot.press("pageup")
		await pilot.pause()
		assert timeline.scroll_y < bottom
		reading = timeline.scroll_y
		app.show(None, "text", "a new line")
		await pilot.pause()
		assert timeline.scroll_y == reading
		await pilot.press("ctrl+end")
		await pilot.pause()
		app.show(None, "text", "another")
		await pilot.pause()
		assert timeline.is_vertical_scroll_end

	_drive(tmp_path, script)


def test_clear_scrolls_the_timeline_up_and_keeps_its_lines(tmp_path: Path) -> None:
	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		timeline = app.query_one(console.Timeline)
		for number in range(40):
			app.show(None, "out", f"old {number}")
		await _enter(app, pilot, "clear")
		await pilot.pause()
		# Nothing old is in view, but every old line can still be scrolled back to.
		assert timeline.scroll_y == 40 and len(timeline.lines) == 40
		assert not app.running
		app.show(None, "out", "new")
		await pilot.pause()
		assert timeline.scroll_y == 40 and "new" in timeline.lines[40].text
		timeline.scroll_home(animate=False)
		await pilot.pause()
		assert "old 0" in timeline.lines[int(timeline.scroll_y)].text

	_drive(tmp_path, script)


def test_tab_completes_commands_options_and_their_values(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.chdir(tmp_path)
	tasks = {"osdi24_kondo": {"path": "aebench/osdi24_kondo"}, "osdi24_eet": {"path": "x"}}
	(tmp_path / "tasks.json").write_text(json.dumps({"tasks": tasks}), encoding="utf-8")
	runs = tmp_path / "runs"

	def tab(line: str) -> str:
		return console.complete(line, runs)[0]

	assert console.complete("c", runs) == ("c", ["clear", "console"])
	assert tab("cl") == "clear "
	assert tab("cupola ta") == "cupola task "
	assert tab("task mon") == "task monitor "
	assert console.complete("task run osdi24_", runs) == (
		"task run osdi24_",
		["osdi24_eet", "osdi24_kondo"],
	)
	assert tab("task run osdi24_k") == "task run osdi24_kondo "
	assert tab("task monitor osdi24_kondo --file-e") == "task monitor osdi24_kondo --file-events "
	assert tab("task monitor x --file-events a") == "task monitor x --file-events all "
	assert tab("task run x --agent claude_n") == "task run x --agent claude_non_api "
	assert tab("log x --format ag") == "log x --format agent "
	assert tab("log --fol") == "log --follow "
	# Commands this checkout does not ship are not offered.
	assert "export" not in console.complete("task ", runs)[1]


def test_tab_leaves_out_commands_and_options_hidden_from_the_help(
	monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
	parser = argparse.ArgumentParser(prog="cupola")
	sub = parser.add_subparsers(dest="command")
	task = sub.add_parser("task", help="Task workflows.")
	task.add_argument("--shown")
	task.add_argument("--hidden", help=argparse.SUPPRESS)
	sub.add_parser("tasks", help=argparse.SUPPRESS)
	monkeypatch.setattr(console, "_parser", lambda: parser)
	runs = tmp_path / "runs"

	assert console.complete("ta", runs) == ("task ", ["task"])
	assert console.complete("task --", runs) == ("task --", ["--help", "--shown"])
	# A hidden command typed in full is still followed to its options.
	assert console.complete("tasks --h", runs) == ("tasks --help ", ["--help"])


def test_tab_completes_paths_and_bare_log_names_from_the_newest_run(tmp_path: Path) -> None:
	run = tmp_path / "runs" / "task_a" / "2026-02-01_00-00"
	run.mkdir(parents=True)
	for name in ("infra.log", "info.md", "result.jsonl"):
		(run / name).write_text("", encoding="utf-8")
	runs = tmp_path / "runs"

	assert console.complete(f"log {tmp_path}/ru", runs) == (f"log {tmp_path}/runs/", ["runs/"])
	assert console.complete("log res", runs) == ("log result.jsonl", ["result.jsonl"])
	assert console.complete("log inf", runs) == ("log inf", ["info.md", "infra.log"])
	assert console.complete("task run zzz", runs) == ("task run zzz", [])
	assert console.complete("runs ta", runs) == ("runs task_a ", ["task_a"])

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		command = app.query_one(console.CommandLine)
		command.load_text("log res")
		await pilot.press("tab")
		assert command.text == "log result.jsonl"
		command.load_text("log inf")
		await pilot.press("tab")
		assert command.text == "log inf"
		assert "info.md  infra.log" in _timeline(app)

	_drive(tmp_path, script)
