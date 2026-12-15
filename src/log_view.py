"""Prints a log file, as is or formatted, and optionally the lines added to it later."""

from __future__ import annotations

import contextlib
import glob
import json
import os
import sys
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from constants import RUN_METADATA_BASENAME
from trace_viewer.exporter import RUNNER_LOG
from trace_viewer.follow import follow_trace

Write = Callable[[str], None]
# What a cupola command started from the console prints, kept in its run directory.
CONSOLE_OUTPUT = "console_output.log"
# The file the console reads a command's output from, set in that command's environment.
CONSOLE_OUTPUT_ENV = "CUPOLA_CONSOLE_OUTPUT"


def show_log(path: Path, *, fmt: str = "raw", follow: bool = False, lines: int = 1000) -> int:
	"""Prints a file's last lines, or lists a directory's files. Returns the exit status."""
	path = path.expanduser()
	needed = path if fmt == "raw" else _run_dir(path) / RUNNER_LOG
	if not (needed.is_file() or (fmt == "raw" and path.is_dir())):
		print(f"no such file: {needed}", file=sys.stderr)
		return 1
	_render(path, fmt, follow=follow, lines=lines, write=lambda line: print(line, flush=True))
	return 0


def find_log(name: str, runs_dir: Path, run: Path | None = None) -> Path:
	"""Returns the path as given if it exists, else a bare name in the run or its monitor directory.

	The run is the newest one when run is None. With no name, returns the run's directory.
	"""
	path, run = Path(name).expanduser(), run or newest_run(runs_dir)
	if run is None or (name and (path.exists() or "/" in name)):
		return path
	for folder in (run, monitor_dir(run)) if name else ():
		if folder is not None and (folder / name).exists():
			return folder / name
	return path if name else run


def newest_run(runs_dir: Path) -> Path | None:
	# Run directories are named by their start time, so the newest sorts last.
	return max(runs_dir.glob("*/20*"), key=lambda run: run.name, default=None)


def recent_runs(runs_dir: Path, task: str | None = None, limit: int = 20) -> list[Path]:
	"""Returns the newest run directories under runs_dir, newest first.

	With task set, only that task's runs are returned.
	"""
	runs = runs_dir.glob(f"{glob.escape(task) if task else '*'}/20*")
	return sorted((run for run in runs if run.is_dir()), key=lambda run: run.name)[::-1][:limit]


def keep_console_output(run_dir: Path) -> None:
	"""Keeps the output of a command started from the console in its run directory.

	The console writes the command's output to the file named in CUPOLA_CONSOLE_OUTPUT. The file is
	hard linked into the run directory as console_output.log, and the console's own name for it is
	removed. Across file systems, console_output.log is a symbolic link to the file. Outside the
	console, nothing is done.
	"""
	source = os.environ.pop(CONSOLE_OUTPUT_ENV, None)
	if not source:
		return
	target = run_dir / CONSOLE_OUTPUT
	with contextlib.suppress(OSError):
		target.unlink(missing_ok=True)
		try:
			os.link(source, target)
		except OSError:
			target.symlink_to(source)
			return
		os.unlink(source)


def monitor_dir(run: Path) -> Path | None:
	"""Returns the run's monitor directory, from its run metadata or else from its result.

	The run metadata is written before the agent starts, so a live run has it. The result is written
	at the end.
	"""
	try:
		metadata = json.loads((run / RUN_METADATA_BASENAME).read_text(encoding="utf-8"))
		if isinstance(metadata, dict) and metadata.get("monitor_dir"):
			return Path(metadata["monitor_dir"])
	except (OSError, ValueError):
		pass
	try:
		result = json.loads((run / "task_result.json").read_text(encoding="utf-8"))
		return Path(result["runtime_result"]["command_monitor"]["trace_path"]).parent
	except (OSError, ValueError, KeyError, TypeError):
		return None


def _render(path: Path, fmt: str, *, follow: bool, lines: int, write: Write) -> None:
	if path.is_dir() and fmt == "raw":
		for entry in sorted(path.iterdir()):
			size = entry.stat().st_size if entry.is_file() else 0
			write(f"{_size(size):>8}  {entry.name}{'/' if entry.is_dir() else ''}")
		return
	if fmt == "agent":

		def show(timestamp: str | None, label: str, summary: object) -> None:
			clock = timestamp[11:19] if timestamp else ""
			write(f"{clock:<8}  {label:<6} {' '.join(str(summary).split())}")

		follow_trace(_run_dir(path), show=show, stop=lambda: not follow)
		return
	with path.open(encoding="utf-8", errors="replace") as handle:
		total, last = 0, deque[str](maxlen=lines or None)
		for total, line in enumerate(handle, 1):
			last.append(line)
		if total > len(last):
			write(f"... {total - len(last)} earlier lines not shown (--lines 0 shows all)")
		for line in last:
			write(line.rstrip("\n"))
		while follow:
			line = handle.readline()
			if line:
				write(line.rstrip("\n"))
			else:
				time.sleep(0.5)


def _run_dir(path: Path) -> Path:
	return path.parent if path.name == RUNNER_LOG else path


def _size(n: float) -> str:
	for unit in ("B", "KB", "MB", "GB"):
		if n < 1024 or unit == "GB":
			return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
		n /= 1024
	return ""
