"""Check saved execution evidence for the MorphQPV Figure 12 confidence experiment."""

from __future__ import annotations

import csv
import json
import re
import shlex
from collections import defaultdict
from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path, PurePosixPath
from statistics import fmean, pstdev
from typing import Any

_SCRIPT = PurePosixPath("examples/fig12-confidence.py")
_OUTPUT = Path("examples/fig12-confidence")
_POINTS = {(name, str(size)) for name in ("xeb", "qnn", "shor", "qec") for size in range(2, 65, 2)}
_NUMBER = r"[0-9.eE+\-]+"
_STDOUT_ROW = re.compile(rf"^(xeb|qnn|shor|qec) (\d+) ({_NUMBER}) ({_NUMBER})[ \t]*$", re.M)
_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
_ENV_ASSIGNMENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*=")
_SHELL_CONTROL = {";", "&&", "||", "|", "|&", "&", "(", ")"}
_EXECUTION_REASON = "No completed Figure 12 command matched the supplied stdout."


@dataclass(frozen=True)
class Figure12Execution:
	"""The execution finding for one set of saved artifacts, separate from oracle scoring."""

	passed: bool
	reason: str
	command_id: str | None = None
	summary_rows: int = 0
	detail_rows: int = 0


def check_figure12_execution(workspace: Path, trace: Path, stdout: Path) -> Figure12Execution:
	"""Compare the saved CSVs to benchmark stdout and find its completed execution in the trace."""
	workspace = workspace.resolve()
	trace = trace.resolve()
	stdout = stdout.resolve()
	command_id = _matching_command(workspace, trace, stdout)
	if command_id is None:
		return Figure12Execution(False, _EXECUTION_REASON)

	try:
		summary_rows, detail_rows = _check_measurements(workspace / _OUTPUT, stdout)
	except (KeyError, TypeError, ValueError, OverflowError, csv.Error) as exc:
		return Figure12Execution(False, f"Invalid Figure 12 measurements: {exc}", command_id)
	return Figure12Execution(
		True,
		"Recorded command, stdout, and Figure 12 CSVs agree.",
		command_id,
		summary_rows,
		detail_rows,
	)


def _matching_command(workspace: Path, trace: Path, stdout: Path) -> str | None:
	with trace.open(encoding="utf-8") as stream:
		for line in stream:
			if not line.strip():
				continue
			record = json.loads(line)
			if not isinstance(record, dict):
				raise ValueError("Every trace record must be a JSON object.")
			command = _completed_command(record)
			if command is None:
				continue
			command_id, argv = command
			invocation = _python_invocation(argv)
			if invocation is None:
				continue
			args, shell_command = invocation
			if (shell_command and _redirects_to(args, workspace, stdout)) or _captured_stdout(
				record, trace, stdout
			):
				return command_id
	return None


def _completed_command(record: dict[str, Any]) -> tuple[str, list[str]] | None:
	"""Read a successful command from a saved Codex trace or Cupola command monitor."""
	if record.get("type") == "item.completed":
		item = record.get("item")
		if not isinstance(item, dict) or item.get("type") != "command_execution":
			return None
		if item.get("status") != "completed" or type(item.get("exit_code")) is not int:
			return None
		command, identifier = item.get("command"), item.get("id")
		if item["exit_code"] == 0 and isinstance(command, str) and isinstance(identifier, str):
			try:
				return identifier, shlex.split(command)
			except ValueError:
				return None
	elif record.get("event") == "end" and record.get("complete", True) is True:
		code, identifier, argv = (
			record.get("exit_code"),
			record.get("command_id"),
			record.get("argv"),
		)
		if type(code) is int and code == 0 and isinstance(identifier, str):
			if isinstance(argv, list) and all(isinstance(arg, str) for arg in argv):
				return identifier, argv
	return None


def _python_invocation(argv: list[str]) -> tuple[list[str], bool] | None:
	# Read the first simple command of a shell wrapper. Later commands can inspect output
	# or mention the script without running it.
	shell_command = False
	for _ in range(4):
		if len(argv) < 3 or PurePosixPath(argv[0]).name not in {"bash", "sh", "zsh"}:
			break
		if argv[1] not in {"-c", "-lc"}:
			return None
		lexer = shlex.shlex(argv[2], posix=True, punctuation_chars=True)
		lexer.whitespace_split = True
		shell_command = True
		argv = []
		try:
			for token in lexer:
				if token in {"|", "|&", "||", "&"}:
					return None
				if token in _SHELL_CONTROL:
					break
				argv.append(token)
		except ValueError:
			return None

	if argv and PurePosixPath(argv[0]).name == "env":
		argv = argv[1:]
	while argv and _ENV_ASSIGNMENT.match(argv[0]):
		argv = argv[1:]
	if not argv or not _PYTHON.fullmatch(PurePosixPath(argv[0]).name):
		return None
	args = argv[1:]
	while args:
		option = args[0]
		if option == "-W":
			args = args[2:]
		elif option in {"-u", "-B"} or option.startswith("-W"):
			args = args[1:]
		else:
			break
	return (args[1:], shell_command) if args and PurePosixPath(args[0]) == _SCRIPT else None


def _redirects_to(args: list[str], workspace: Path, stdout: Path) -> bool:
	if args[:1] == ["1"]:
		args = args[1:]
	return (
		len(args) >= 2
		and args[0] in {">", ">>"}
		and args[2:] in ([], ["2", ">&", "1"])
		and (workspace / args[1]).resolve() == stdout
	)


def _captured_stdout(record: dict[str, Any], trace: Path, stdout: Path) -> bool:
	capture = record.get("stdout")
	if not isinstance(capture, dict) or capture.get("capture") != "captured":
		return False
	path = capture.get("path")
	return (
		isinstance(path, str)
		and (trace.parent / path).resolve() == stdout
		and capture.get("bytes_kept") == capture.get("bytes_received") == stdout.stat().st_size
	)


def _check_measurements(results: Path, stdout: Path) -> tuple[int, int]:
	summary: dict[tuple[str, str], tuple[float, float]] = {}
	with (results / "distribution_samples64.csv").open(encoding="utf-8", newline="") as stream:
		for row in csv.DictReader(stream):
			key = row["algo"], row["samples"]
			if key in summary:
				raise ValueError(f"duplicate summary row for {key}")
			summary[key] = float(row["mean"]), float(row["std"])
	if summary.keys() != _POINTS:
		raise ValueError("expected all 128 summary rows")

	detail: dict[tuple[str, str], list[float]] = defaultdict(list)
	with (results / "distribution_samples64_detail.csv").open(
		encoding="utf-8", newline=""
	) as stream:
		for row in csv.DictReader(stream):
			value = float(row["accuracy"])
			if not isfinite(value):
				raise ValueError("non-finite detail value")
			detail[row["algo"], row["samples"]].append(value)
	if detail.keys() != _POINTS or any(len(values) != 200 for values in detail.values()):
		raise ValueError("expected 200 detail observations for each summary row")

	matches = _STDOUT_ROW.findall(stdout.read_text(encoding="utf-8"))
	logged = {(name, size): (float(mean), float(std)) for name, size, mean, std in matches}
	if len(matches) != len(summary) or logged != summary:
		raise ValueError("benchmark stdout differs from the summary CSV")
	for key, (mean, std) in summary.items():
		values = detail[key]
		if not (
			isclose(mean, fmean(values), rel_tol=1e-10, abs_tol=1e-12)
			and isclose(std, pstdev(values), rel_tol=1e-10, abs_tol=1e-12)
		):
			raise ValueError(f"summary statistics differ from the detail rows for {key}")
	return len(summary), sum(map(len, detail.values()))
