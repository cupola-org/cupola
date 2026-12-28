"""Cupola full screen, with a command line on top and one timeline below it.

The timeline merges the agent's events from the newest run, as cupola trace follow shows them, with
the output of the commands typed above, shown as cupola lines. The runs command lists earlier runs,
and use shows one of them in place of the newest.

A task run or task monitor typed here writes its output to a file, so it keeps going after the
console quits. The command keeps that file in its run directory as console_output.log, and a console
opened later shows it again while the run goes on.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from rich.console import RenderableType
from rich.table import Table
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.geometry import Size
from textual.message import Message
from textual.theme import Theme
from textual.widgets import Footer, RichLog, Static, TextArea

from constants import RUN_METADATA_BASENAME
from log_view import (
	CONSOLE_OUTPUT,
	CONSOLE_OUTPUT_ENV,
	find_log,
	monitor_dir,
	newest_run,
	recent_runs,
)
from project_config import load_project_config
from runtime.agents import AGENT_SCRIPT, agent_search_dirs
from trace_viewer import follow_latest, run_alive

if TYPE_CHECKING:
	from typing_extensions import Self

_CUPOLA = [sys.executable, "-m", "cli"]
HISTORY = "history"
# An agent event's summary, such as a failed command's output, is cut after this many characters.
_EVENT_CHARS = 500
# A dark slate background with off-white text is easier to read than the terminal's black.
_ORANGE, _TEAL, _PINK = "#ffa62b", "#4fd1c5", "#ff8fa3"
_THEME = Theme(
	name="cupola",
	primary=_ORANGE,
	accent=_ORANGE,
	foreground="#e6e8ec",
	background="#23272e",
	surface="#23272e",
	panel="#2d323b",
	error=_PINK,
	warning="#e0af68",
	success="#9ece6a",
	dark=True,
)
_LABEL_STYLES = {
	"shell": "#7aa2f7",
	"Bash": "#7aa2f7",
	"edit": "#e0af68",
	"Edit": "#e0af68",
	"Write": "#e0af68",
	"error": _PINK,
	"done": "#9ece6a",
	"run": "bold",
	"cupola": _TEAL,
}
# Python logging and structlog lines at info level or below.
_QUIET_LINE = re.compile(r"(INFO|DEBUG):|\S+ \[(info|debug) *\]")
# Commands the console runs itself.
_OWN_COMMANDS = ("clear", "exit", "quit", "runs", "stop", "use")
# Commands that start a run, which keeps going after the console quits.
_RUN_COMMANDS = (["task", "run"], ["task", "monitor"])


def launch_shell(session_dir: Path, runs_dir: Path) -> int:
	"""Runs the shell in this terminal until it is quit, following runs under runs_dir.

	After the console quits, it prints each run it started that is still going.
	"""
	app = CupolaConsole(session_dir, runs_dir)
	code = app.run() or 0
	for process in app.running:
		if process.pid in app.run_args and process.poll() is None:
			command = shlex.join(app.run_args[process.pid])
			print(
				f"cupola {command} keeps going as process {process.pid}. Its output is saved in "
				f"its run directory as {CONSOLE_OUTPUT}. cupola console follows it again, and stop "
				"there stops it."
			)
	return code


def complete(line: str, runs_dir: Path, run: Path | None = None) -> tuple[str, list[str]]:
	"""Completes the line's last word. Returns the new line and the names that fit.

	The word is a cupola command, option or option value where the CLI expects one, with task ids
	for a task and agent names after --agent, and else a path. After log, a name without / is also
	looked up in the run and its monitor directory, the newest run when run is None. A word that
	fits one name alone is followed by a space.
	"""
	head, space, word = line.rpartition(" ")
	words, paths = _command_words(head.split(), runs_dir)
	names = sorted({name for name in words if name.startswith(word)})
	if not paths or word.startswith("-"):
		if not names:
			return line, []
		end = " " if len(names) == 1 else ""
		return head + space + os.path.commonprefix(names) + end, names
	folder, slash, prefix = word.rpartition("/")
	bases: list[Path | None] = [Path(folder or "/").expanduser() if slash else Path.cwd()]
	run = run or newest_run(runs_dir)
	if not slash and run is not None and line.split()[:1] in (["log"], ["cupola"]):
		bases += [run, monitor_dir(run)]
	words_fit = names[:]
	names = sorted(
		{
			*names,
			*(
				entry.name + ("/" if entry.is_dir() else "")
				for base in bases
				if base is not None and base.is_dir()
				for entry in base.iterdir()
				if entry.name.startswith(prefix) and (prefix or not entry.name.startswith("."))
			),
		}
	)
	if not names:
		return line, []
	end = " " if names == words_fit and len(names) == 1 else ""
	return head + space + folder + slash + os.path.commonprefix(names) + end, names


def _command_words(typed: list[str], runs_dir: Path) -> tuple[list[str], bool]:
	"""Returns the words the CLI takes after the typed ones, and whether a path fits there too.

	It walks the CLI's own parser. Commands and options hidden from the help, and commands this
	checkout does not ship, are left out. After runs, the words are the tasks that have runs.
	"""
	parser = _parser()
	typed = typed[1:] if typed[:1] == ["cupola"] else typed
	if not typed:
		return [*_shown_subcommands(parser), *_OWN_COMMANDS], False
	if typed == ["runs"]:
		return sorted({run.parent.name for run in recent_runs(runs_dir, limit=1000)}), False
	if typed[0] in _OWN_COMMANDS:
		return [], typed == ["use"]
	value_of: argparse.Action | None = None
	for word in typed:
		if value_of is not None:
			value_of = None
		elif word in parser._option_string_actions:
			action = parser._option_string_actions[word]
			value_of = action if action.nargs != 0 else None
		elif word in _subcommands(parser):
			parser = _subcommands(parser)[word]
	if value_of is not None:
		if value_of.choices:
			return [str(choice) for choice in value_of.choices], False
		if value_of.dest == "agent":
			return _agent_names(), False
		return [], True
	options = [
		option
		for action in parser._actions
		if action.help is not argparse.SUPPRESS
		for option in action.option_strings
	]
	if _subcommands(parser):
		return [*_shown_subcommands(parser), *options], False
	takes_task = any(action.dest == "task_ref" for action in parser._actions)
	return [*options, *(_task_ids() if takes_task else [])], True


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
	for action in parser._actions:
		if isinstance(action, argparse._SubParsersAction):
			return dict(action.choices)
	return {}


def _shown_subcommands(parser: argparse.ArgumentParser) -> list[str]:
	"""Returns the subcommands the help lists, without the ones this checkout does not ship."""
	hidden = {
		choice.dest
		for action in parser._actions
		if isinstance(action, argparse._SubParsersAction)
		for choice in action._choices_actions
		if choice.help is argparse.SUPPRESS
	}
	return [
		name
		for name, subparser in _subcommands(parser).items()
		if name not in hidden and subparser.get_default("unavailable") is None
	]


@functools.cache
def _parser() -> argparse.ArgumentParser:
	from cli import _build_parser

	return _build_parser()


def _task_ids() -> list[str]:
	"""Returns the task ids registered in the project's tasks.json."""
	# A broken project config leaves out the task ids, and Tab still completes the rest.
	try:
		return sorted(load_project_config(Path.cwd()).registry.tasks)
	except Exception:
		return []


def _agent_names() -> list[str]:
	"""Returns the names of the agents found in the project and in Cupola's own agents directory."""
	try:
		root: Path | None = load_project_config(Path.cwd()).root
	except Exception:
		root = None
	return sorted(
		path.parent.name
		for base in agent_search_dirs(root)
		for path in base.glob(f"*/{AGENT_SCRIPT}")
	)


class CommandLine(TextArea):
	"""The command being typed. Enter runs it.

	Up and Down walk through the commands typed before, kept in history_path. Tab completes a
	command, an option or a path.
	"""

	BINDINGS = [Binding("up", "history(-1)", show=False), Binding("down", "history(1)", show=False)]

	class Submitted(Message):
		def __init__(self, text: str) -> None:
			super().__init__()
			self.text = text

	def __init__(
		self, history_path: Path, complete: Callable[[str], str] = str, **kwargs: Any
	) -> None:
		super().__init__(soft_wrap=True, compact=True, **kwargs)
		self.history_path, self.complete = history_path, complete
		try:
			self.typed = history_path.read_text(encoding="utf-8").splitlines()[-1000:]
		except OSError:
			self.typed = []
		self.position = len(self.typed)

	def action_history(self, step: int) -> None:
		self.position = min(max(self.position + step, 0), len(self.typed))
		self.load_text(self.typed[self.position] if self.position < len(self.typed) else "")
		self.move_cursor(self.document.end)

	async def _on_key(self, event: events.Key) -> None:
		if event.key not in ("enter", "tab"):
			await super()._on_key(event)
			return
		event.stop()
		event.prevent_default()
		if event.key == "tab":
			self.load_text(self.complete(self.text))
			self.move_cursor(self.document.end)
			return
		text = " ".join(self.text.split())
		if text and self.typed[-1:] != [text]:
			self.typed.append(text)
			self.history_path.parent.mkdir(parents=True, exist_ok=True)
			with self.history_path.open("a", encoding="utf-8") as handle:
				handle.write(text + "\n")
		self.position = len(self.typed)
		self.post_message(self.Submitted(text))
		self.clear()


class Timeline(RichLog):
	"""The console's output. clear scrolls it up out of view, as clear does in a terminal."""

	def __init__(self, **kwargs: Any) -> None:
		super().__init__(**kwargs)
		# The first line written after the last clear, while those lines fit in the view.
		self.cleared_at: int | None = None

	def clear_view(self) -> None:
		"""Starts new lines at the top of the view, and keeps the old ones above it."""
		self.cleared_at = len(self.lines)
		self._keep_cleared()
		self.scroll_end(animate=False)

	def write(
		self,
		content: RenderableType | object,
		width: int | None = None,
		expand: bool = False,
		shrink: bool = True,
		scroll_end: bool | None = None,
		animate: bool = False,
	) -> Self:
		super().write(content, width, expand, shrink, scroll_end, animate)
		self._keep_cleared()
		return self

	def _keep_cleared(self) -> None:
		# Rows past the last line show blank. One view's height of them below the cleared lines
		# lets the view start at the first new line.
		if self.cleared_at is None:
			return
		height = self.scrollable_content_region.height
		if len(self.lines) - self.cleared_at >= height:
			self.cleared_at = None
			return
		self.virtual_size = Size(self.virtual_size.width, self.cleared_at + height)


class _Shown(Message):
	"""An event or output line, sent from the threads that read them."""

	def __init__(self, timestamp: str | None, label: str, summary: Any) -> None:
		super().__init__()
		self.timestamp, self.label, self.summary = timestamp, label, summary


class _Exited(Message):
	def __init__(self, process: subprocess.Popen[bytes]) -> None:
		super().__init__()
		self.process = process


class CupolaConsole(App[int]):
	CSS = """
	#command-box { height: auto; border: round $accent; padding: 0 1; background: $panel; }
	#prompt { width: auto; }
	#command { height: auto; border: none; padding: 0; background: $panel; }
	#status { padding: 0 1; height: 1; background: $boost; text-wrap: nowrap; text-overflow: ellipsis; }
	#timeline { height: 1fr; background: $background; border-top: solid $foreground 25%; }
	"""
	AUTO_FOCUS = "#command"
	BINDINGS = [
		Binding("ctrl+c", "interrupt", "Interrupt", priority=True),
		Binding("ctrl+q", "leave", "Quit", priority=True),
		Binding("pageup", "scroll('page_up')", "Scroll", priority=True),
		Binding("pagedown", "scroll('page_down')", show=False, priority=True),
		Binding("ctrl+home", "scroll('home')", show=False, priority=True),
		Binding("ctrl+end", "scroll('end')", show=False, priority=True),
	]

	def __init__(self, session_dir: Path, runs_dir: Path) -> None:
		super().__init__()
		self.session_dir, self.runs_dir = session_dir, runs_dir
		self.closing = threading.Event()
		self.running: list[subprocess.Popen[bytes]] = []
		# The commands of the runs started here, by process, which quitting leaves going.
		self.run_args: dict[int, list[str]] = {}
		# The processes whose output this console shows, so a run's output is shown once.
		self.read_pids: set[int] = set()
		# The runs sent an interrupt. A second one could cut their cleanup short.
		self.stopping: set[int] = set()
		# Set by a quit or Ctrl-C that only warned. The next one quits.
		self.quit_armed = False
		self.run_dir: Path | None = None
		# The run chosen with use, and the newest run when it was chosen. A newer run ends the choice.
		self.chosen: Path | None = None
		self.newest_at_choice: Path | None = None
		# The runs the last runs command listed, so use can take a number from it.
		self.listed: list[Path] = []
		self.task_command: list[str] = []
		self.commands = _LineCounter(b'"event": "end"')
		self.snapshots = _LineCounter(b"\n")

	def compose(self) -> ComposeResult:
		with Horizontal(id="command-box"):
			yield Static("[bold $accent]cupola[/][dim]>[/] ", id="prompt")
			yield CommandLine(self.session_dir / HISTORY, self.complete_command, id="command")
		yield Static(id="status")
		yield Timeline(id="timeline", wrap=True)
		yield Footer()

	def on_mount(self) -> None:
		self.register_theme(_THEME)
		self.theme = "cupola"
		threading.Thread(target=self._follow_runs, daemon=True).start()
		self.update_status()
		self.set_interval(1, self.update_status)

	def on_unmount(self) -> None:
		self.closing.set()

	def _follow_runs(self) -> None:
		def show(timestamp: str | None, label: str, summary: Any) -> None:
			text = " ".join(str(summary).split())
			if len(text) > _EVENT_CHARS:
				text = text[:_EVENT_CHARS] + " ..."
			self.post_message(_Shown(timestamp, label, text))

		follow_latest(self.runs_dir, show=show, stop=self.closing.is_set, chosen=self.chosen_run)

	def chosen_run(self) -> Path | None:
		"""Returns the run chosen with use, until a newer run starts."""
		if self.chosen is not None and newest_run(self.runs_dir) != self.newest_at_choice:
			self.chosen = None
		return self.chosen

	@on(_Shown)
	def _show_message(self, message: _Shown) -> None:
		self.show(message.timestamp, message.label, message.summary)

	def on_command_line_submitted(self, message: CommandLine.Submitted) -> None:
		self.quit_armed = False
		try:
			args = shlex.split(message.text)
		except ValueError as error:
			self.show(_now(), "error", error)
			return
		args = args[1:] if args[:1] == ["cupola"] else args
		if args in (["exit"], ["quit"]):
			self.action_leave()
		elif args == ["clear"]:
			self.query_one(Timeline).clear_view()
		elif args[:1] == ["runs"]:
			self.list_runs(args[1:])
		elif args[:1] == ["use"]:
			self.use_run(args[1:])
		elif args == ["stop"]:
			self.stop_run()
		elif args:
			self.start(self._in_chosen_run(args))

	def complete_command(self, text: str) -> str:
		"""Completes the last word on Tab, and lists the names that fit when it cannot go further."""
		completed, names = complete(text, self.runs_dir, self.chosen_run())
		if completed == text and len(names) > 1:
			self.show(None, "cupola", "  ".join(names))
		return completed

	def list_runs(self, words: list[str]) -> None:
		"""Shows the newest runs, numbered for use, of every task or of the one task named."""
		if len(words) > 1:
			self.show(_now(), "error", "runs takes at most one task name")
			return
		self.listed = recent_runs(self.runs_dir, words[0] if words else None)
		if not self.listed:
			self.show(_now(), "cupola", f"No runs under {_short(self.runs_dir)}")
			return
		width = max(len(run.parent.name) for run in self.listed)
		for number, run in enumerate(self.listed, 1):
			mark = "*" if run == self.run_dir else " "
			started = _started(run)
			when = f"{started:%Y-%m-%d %H:%M}" if started else run.name
			state = _run_state(run, started) if started else ""
			agent = _run_agent(run) or ""
			line = f"{mark}{number:>3}  {run.parent.name:<{width}}  {when}  {agent:<14} {state}"
			self.show(_now() if number == 1 else None, "cupola", line)
		self.show(None, "cupola", "use <n> shows run n, * marks the run shown now.")

	def use_run(self, words: list[str]) -> None:
		"""Shows the run given by its number in the last runs list, or by its directory.

		The timeline, the status line and log use the run until another is chosen or a newer run
		starts.
		"""
		if len(words) != 1:
			self.show(_now(), "error", "use takes a number from runs, or a run directory")
			return
		listed = self.listed or recent_runs(self.runs_dir)
		if words[0].isdigit() and 1 <= int(words[0]) <= len(listed):
			run = listed[int(words[0]) - 1]
		else:
			run = Path(words[0]).expanduser()
			if not run.is_dir():
				run = self.runs_dir / words[0]
		if not (run.is_dir() and _started(run)):
			self.show(_now(), "error", f"No run {words[0]}. runs lists the runs.")
			return
		self.chosen, self.newest_at_choice = run, newest_run(self.runs_dir)
		self.show(
			_now(),
			"cupola",
			f"Showing {run.parent.name}/{run.name} until you choose another run or a new run starts.",
		)

	def _in_chosen_run(self, args: list[str]) -> list[str]:
		"""Points a bare file name after log at the chosen run, or adds the run when none is given."""
		run = self.chosen_run()
		if run is None or args[:1] != ["log"]:
			return args
		actions, skip, index = _subcommands(_parser())["log"]._option_string_actions, False, 0
		for position, word in enumerate(args[1:], 1):
			if skip:
				skip = False
			elif word in actions:
				skip = actions[word].nargs != 0
			elif not word.startswith("-"):
				index = position
				break
		name = args[index] if index else ""
		path = find_log(name, self.runs_dir, run)
		if name and str(path) == name and "/" not in name and not path.exists():
			path = run / name
		return [*args[:index], str(path), *args[index + 1 :]] if index else [*args, str(path)]

	def start(self, args: list[str]) -> None:
		"""Runs a cupola command in the background and shows its output.

		A run writes its output to a file under the session directory, so it keeps going after the
		console quits. Other commands write to a pipe, and quitting interrupts them.
		"""
		is_run = args[:2] in _RUN_COMMANDS
		if is_run:
			self.task_command = args
		self.show(_now(), "cupola", f"$ cupola {shlex.join(args)}")
		env = {**os.environ, "PYTHONUNBUFFERED": "1"}
		output: IO[bytes] | int = subprocess.PIPE
		if is_run:
			(self.session_dir / "output").mkdir(parents=True, exist_ok=True)
			stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S_")
			fd, name = tempfile.mkstemp(".log", stamp, self.session_dir / "output")
			output, env[CONSOLE_OUTPUT_ENV] = os.fdopen(fd, "wb"), name
			# The thread that reads the output closes it.
			reader = open(name, "rb")
		# Runs in its own session, so a Ctrl-C reaches it only when forwarded, and the console's exit
		# does not reach it.
		process = subprocess.Popen(
			[*_CUPOLA, *args],
			stdin=subprocess.DEVNULL,
			stdout=output,
			stderr=subprocess.STDOUT,
			start_new_session=True,
			env=env,
		)
		self.running.append(process)
		self.read_pids.add(process.pid)
		if is_run:
			assert not isinstance(output, int)
			output.close()
			self.run_args[process.pid] = args
			threading.Thread(
				target=self._read_file,
				args=(reader, lambda: process.poll() is not None, process),
				daemon=True,
			).start()
		else:
			threading.Thread(target=self._read_output, args=(process,), daemon=True).start()

	def _read_output(self, process: subprocess.Popen[bytes]) -> None:
		assert process.stdout is not None
		for raw in process.stdout:
			self.post_message(_Shown(_now(), "cupola", _line(raw)))
		process.wait()
		self.post_message(_Exited(process))

	def _read_file(
		self,
		handle: IO[bytes],
		done: Callable[[], bool],
		process: subprocess.Popen[bytes] | None = None,
	) -> None:
		"""Shows the lines written to a file until done returns True and the rest is shown."""
		pending = b""
		with handle:
			while not self.closing.is_set():
				# Checked before reading, so the last lines are never missed.
				finished = done()
				chunk = handle.read()
				*lines, pending = (pending + chunk).split(b"\n")
				for raw in lines + ([pending] if finished and pending else []):
					self.post_message(_Shown(_now(), "cupola", _line(raw)))
				if finished:
					break
				if not chunk:
					time.sleep(0.2)
		if process is not None and process.poll() is not None:
			self.post_message(_Exited(process))

	def _read_saved_output(self, run: Path) -> None:
		"""Shows the output a run started from a console saved, if no other reader shows it here."""
		pid, saved = _run_pid(run), run / CONSOLE_OUTPUT
		if pid is None or pid in self.read_pids or not saved.is_file():
			return
		self.read_pids.add(pid)
		threading.Thread(
			target=self._read_file,
			args=(saved.open("rb"), lambda: run_alive(run) is not True),
			daemon=True,
		).start()

	@on(_Exited)
	def _finished(self, message: _Exited) -> None:
		self.running.remove(message.process)
		code = message.process.returncode
		self.show(_now(), "cupola" if code == 0 else "error", f"[exit {code}]")

	def stop_run(self) -> None:
		"""Interrupts the run the status line shows, also one this console did not start."""
		run, pid = self.run_dir, _run_pid(self.run_dir) if self.run_dir else None
		if run is None or pid is None or run_alive(run) is not True:
			self.show(_now(), "error", "The run in view is not going. runs and use choose a run.")
			return
		self._interrupt_run(pid)

	def _interrupt_run(self, pid: int) -> None:
		"""Sends the run one interrupt, as Ctrl-C does in the terminal that started it.

		The run then removes its containers and ends without a result. A second interrupt could
		stop that cleanup, so it is not sent.
		"""
		if pid in self.stopping:
			self.show(_now(), "cupola", "The run is stopping. It removes its containers first.")
			return
		self.stopping.add(pid)
		try:
			# The process group of a run started from a console holds the run's commands too.
			if os.getpgid(pid) == pid:
				os.killpg(pid, signal.SIGINT)
			else:
				os.kill(pid, signal.SIGINT)
		except ProcessLookupError:
			return
		self.show(
			_now(), "cupola", "Interrupt sent to the run. It removes its containers and stops."
		)

	def action_interrupt(self) -> None:
		if self.running and self.running[-1].pid in self.run_args:
			self._interrupt_run(self.running[-1].pid)
		elif self.running:
			os.killpg(self.running[-1].pid, signal.SIGINT)
			self.show(_now(), "cupola", "Interrupt sent to the running command.")
		elif self.quit_armed:
			self.exit(0)
		else:
			self.quit_armed = True
			self.show(_now(), "cupola", "Nothing is running; Ctrl-C again or Ctrl-Q quits.")

	def action_leave(self) -> None:
		"""Quits, after a second Ctrl-Q when commands other than runs are still going.

		Those commands are interrupted. Runs keep going.
		"""
		others = [process for process in self.running if process.pid not in self.run_args]
		if others and not self.quit_armed:
			self.quit_armed = True
			self.show(
				_now(),
				"cupola",
				f"{len(others)} command(s) running; Ctrl-Q again stops them and quits. Runs keep "
				"going.",
			)
			return
		for process in others:
			os.killpg(process.pid, signal.SIGINT)
		self.exit(0)

	def update_status(self) -> None:
		self.query_one("#status", Static).update(Text(self.status()))

	def status(self) -> str:
		if self.run_dir is None:
			return f"Waiting for a run under {_short(self.runs_dir)}"
		task, parts = self.run_dir.parent.name, []
		agent = _run_agent(self.run_dir)
		if agent is None and len(self.task_command) > 2 and Path(self.task_command[2]).name == task:
			agent = _option(self.task_command, "--agent")
		if agent:
			parts.append(agent)
		started = _started(self.run_dir)
		if started is None:
			return task
		if self.chosen is not None and self.chosen == self.run_dir:
			task = f"{task} {started:%Y-%m-%d %H:%M} (chosen)"
		if _run_pid(self.run_dir) in self.stopping and run_alive(self.run_dir):
			parts.append("stopping")
		else:
			parts.append(_run_state(self.run_dir, started))
		monitor = _monitor_dir(self.run_dir, started)
		if monitor is not None:
			parts.append(f"{self.commands(monitor / 'commands.jsonl')} commands")
			parts.append(f"{self.snapshots(monitor / 'workdir_snapshots.jsonl')} snapshots")
		return " \u00b7 ".join([task, *parts])

	def show(self, timestamp: str | None, label: str, summary: Any) -> None:
		if label == "run":
			chosen = self.chosen
			if chosen is not None and f"{chosen.parent.name}/{chosen.name}" == summary:
				self.run_dir = chosen
			else:
				self.run_dir = self.runs_dir / str(summary)
			self._read_saved_output(self.run_dir)
		row = Table.grid(padding=(0, 1), expand=True)
		row.add_column(width=8, style="dim")
		row.add_column(width=8, no_wrap=True, overflow="crop", style=_LABEL_STYLES.get(label, ""))
		row.add_column(ratio=1, overflow="fold")
		text = Text.from_ansi(str(summary))
		if label == "error":
			text.stylize(_PINK)
		elif label == "cupola" and _QUIET_LINE.match(text.plain):
			text.stylize("dim")
		row.add_row(timestamp[11:19] if timestamp else "", label, text)
		timeline = self.query_one(Timeline)
		# Follow new lines only when already at the bottom, so reading back is not interrupted.
		timeline.write(row, expand=True, scroll_end=timeline.is_vertical_scroll_end)

	def action_scroll(self, where: str) -> None:
		getattr(self.query_one(Timeline), f"scroll_{where}")(animate=False)


class _LineCounter:
	"""Counts lines holding a marker in a growing file, reading only what was added."""

	def __init__(self, marker: bytes) -> None:
		self.marker, self.path, self.offset, self.count = marker, Path(), 0, 0

	def __call__(self, path: Path) -> int:
		if path != self.path:
			self.path, self.offset, self.count = path, 0, 0
		try:
			with path.open("rb") as handle:
				handle.seek(self.offset)
				chunk = handle.read()
		except OSError:
			return self.count
		end = chunk.rfind(b"\n") + 1
		self.count += chunk[:end].count(self.marker)
		self.offset += end
		return self.count


def _monitor_dir(run_dir: Path, started: datetime) -> Path | None:
	"""The command monitor's directory for the run, the newest one begun after the run started."""
	metas = [
		meta
		for meta in (run_dir.parent / "monitor").glob("*/trace_meta.json")
		if meta.stat().st_mtime >= started.timestamp()
	]
	newest = max(metas, key=lambda meta: meta.stat().st_mtime, default=None)
	return newest.parent if newest else None


def _started(run_dir: Path) -> datetime | None:
	"""Returns the run's start time, from its directory name."""
	try:
		started = datetime.strptime(run_dir.name[:19], "%Y-%m-%d_%H-%M-%S")
	except ValueError:
		return None
	return started.replace(tzinfo=timezone.utc)


def _run_state(run_dir: Path, started: datetime) -> str:
	"""Returns the run's status and how long it took, or how long it has been running."""
	try:
		result = json.loads((run_dir / "task_result.json").read_text())
		ended = datetime.fromisoformat(result["finished_at"].replace("Z", "+00:00"))
		return f"{result['status']} after {_clock(ended - started)}"
	except (OSError, ValueError, KeyError, TypeError):
		pass
	if run_alive(run_dir) is False:
		return "ended without a result"
	return f"running {_clock(datetime.now(timezone.utc) - started)}"


def _run_agent(run_dir: Path) -> str | None:
	"""Returns the agent named in the run metadata, or None for a run that has none yet."""
	try:
		agent = json.loads((run_dir / RUN_METADATA_BASENAME).read_text(encoding="utf-8"))["agent"]
	except (OSError, ValueError, KeyError, TypeError):
		return None
	return agent if isinstance(agent, str) else None


def _run_pid(run_dir: Path) -> int | None:
	"""Returns the process the run metadata names, or None for a run that names none."""
	try:
		pid = json.loads((run_dir / RUN_METADATA_BASENAME).read_text(encoding="utf-8"))["pid"]
	except (OSError, ValueError, KeyError, TypeError):
		return None
	return pid if isinstance(pid, int) else None


def _line(raw: bytes) -> str:
	"""Returns an output line as text, keeping what follows the last carriage return."""
	return raw.decode(errors="replace").rstrip("\n").split("\r")[-1]


def _short(path: Path) -> str:
	"""Returns the path with the home directory written as ~."""
	home, text = str(Path.home()), str(path)
	return "~" + text[len(home) :] if text.startswith(home + os.sep) else text


def _option(args: list[str], name: str) -> str | None:
	for index, arg in enumerate(args):
		if arg == name and index + 1 < len(args):
			return args[index + 1]
		if arg.startswith(f"{name}="):
			return arg.partition("=")[2]
	return None


def _clock(elapsed: timedelta) -> str:
	minutes, seconds = divmod(max(int(elapsed.total_seconds()), 0), 60)
	hours, minutes = divmod(minutes, 60)
	return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def _now() -> str:
	return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
