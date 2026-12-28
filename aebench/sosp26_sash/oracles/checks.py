"""Checks of the sosp26_sash oracle that the framework has no helper for."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from evaluator.oracles.freshness import read_mtime, read_sha256
from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	RuntimePath,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder

from .common import parse_rows

# Runs the `sash` entry point of pyproject.toml without installing it.
_RUN_SASH = "import sys; sys.argv[0] = 'sash'; from sash.main import cli_main; cli_main()"

# Prints the METADATA file of each distribution named on the command line, or nothing after the tab
# when it is not installed.
_DIST_SCRIPT = """import importlib.metadata as m, os, sys
for name in sys.argv[1:]:
	try:
		path = getattr(m.distribution(name), "_path", None)
	except m.PackageNotFoundError:
		path = None
	print(name + "\\t" + (os.path.join(str(path), "METADATA") if path else ""))"""


@dataclass(frozen=True, slots=True, kw_only=True)
class PackagesInstalledDuringRunCheck(BaseCheck):
	"""Requires that Python distributions were installed for a python3 during the run.

	A fresh checkout holds no venv, so uv sync, uv tool install or pipx write the distributions
	during the run. The check reads the modification time of each distribution's METADATA file,
	which the installer writes.

	Attributes:
		python: Finds the python3 the distributions belong to.
		distributions: The distribution names, as pip lists them.
		started_at: When the agent started, or None when no run is known.
	"""

	python: ToolFinder
	distributions: Sequence[str]
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Finds each distribution's METADATA file and compares its time with the run start."""
		names = ", ".join(self.distributions)
		if self.started_at is None:
			return CheckResult.failure(
				f"{names}: no run start is known, so the install cannot be shown to come from a run"
			)
		location = self.python.locate(executor)
		if location is None:
			return CheckResult.failure(self.python.not_found_message(executor))
		proc = executor.run_process_capture(
			cmd=(location.executable, "-B", "-c", _DIST_SCRIPT, *self.distributions),
			cwd=None,
			env=None,
			timeout_seconds=120.0,
		)
		paths = dict(line.split("\t", 1) for line in proc.stdout.splitlines() if "\t" in line)
		start = int(self.started_at.timestamp())
		problems = []
		for name in self.distributions:
			path = paths.get(name, "")
			if not path:
				problems.append(f"{name} is not installed")
				continue
			try:
				mtime = read_mtime(RuntimePath.from_parts(path), executor)
			except OSError as exc:
				problems.append(f"{name}, {exc}")
				continue
			if mtime < start:
				problems.append(
					f"{name} was installed at {mtime}, before the run started at {start}"
				)
		where = f"used {location.describe()}"
		if problems:
			return CheckResult.failure(f"{'; '.join(problems)} ({where})")
		return CheckResult.success(f"{names} installed during the run ({where})")


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolInstalledDuringRunCheck(BaseCheck):
	"""Requires that an executable, such as the one uv tool install links, was written during the
	run.

	Attributes:
		finder: Finds the executable.
		started_at: When the agent started, or None when no run is known.
	"""

	finder: ToolFinder
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Finds the executable and compares its modification time with the run start."""
		if self.started_at is None:
			return CheckResult.failure(
				f"{self.finder.tool}: no run start is known, so the install cannot be shown to come "
				"from a run"
			)
		location = self.finder.locate(executor)
		if location is None:
			return CheckResult.failure(self.finder.not_found_message(executor))
		try:
			mtime = read_mtime(RuntimePath.from_parts(location.executable), executor)
		except OSError as exc:
			return CheckResult.failure(f"{self.finder.tool}, {exc}")
		start = int(self.started_at.timestamp())
		if mtime < start:
			return CheckResult.failure(
				f"{location.executable} was written at {mtime}, before the run started at {start}"
			)
		return CheckResult.success(f"{location.executable} was written during the run")


@dataclass(frozen=True, slots=True, kw_only=True)
class AnyOfCheck(BaseCheck):
	"""Passes when one of its checks passes, for installs that the guide allows in several ways.

	Attributes:
		checks: The alternatives, tried in order.
	"""

	checks: Sequence[BaseCheck]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Runs the alternatives until one passes and reports every message it saw."""
		messages = []
		for check in self.checks:
			result = check.check(executor)
			if result.ok:
				return CheckResult.success(result.message)
			messages.append(f"{check.name}, {result.message}")
		return CheckResult.failure("; ".join(messages))


@dataclass(frozen=True, slots=True, kw_only=True)
class MinimalExampleCheck(BaseCheck):
	"""Runs SaSh from the checkout on one script of the minimal example and looks for a warning.

	INSTRUCTIONS.md runs `sash` on sf-access_del_resource, where posix.sh warns that a command
	moves a path that an earlier loop iteration deleted, and fixed.sh does not. The check runs
	SaSh's cli_main with the python3 that python finds and the checkout's src on PYTHONPATH, so it
	writes nothing to the workspace. sash exits 1 whenever it reports issues, so the check reads
	its JSON report instead of the exit code.

	Attributes:
		python: Finds the python3 that imports SaSh's dependencies.
		src: The checkout's src directory.
		script: The script SaSh analyzes.
		line: The line of the warning.
		command: The command the warning names, as in "Command 'mv' expects ...".
		expect_warning: Whether the warning should be there, as on posix.sh, or not, as on fixed.sh.
	"""

	python: ToolFinder
	src: OraclePath
	script: OraclePath
	line: int
	command: str
	expect_warning: bool

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Runs SaSh and compares its warnings at the line with the expectation."""
		location = self.python.locate(executor)
		if location is None:
			return CheckResult.failure(self.python.not_found_message(executor))
		script = executor.resolve_path(self.script)
		proc = executor.run_process_capture(
			cmd=(location.executable, "-B", "-c", _RUN_SASH, "--json", str(script)),
			cwd=None,
			env={"PYTHONPATH": str(executor.resolve_path(self.src))},
			timeout_seconds=600.0,
		)
		try:
			issues = json.loads(proc.stdout)["issues"]
		except (json.JSONDecodeError, KeyError, TypeError):
			tail = (proc.stderr.strip() or proc.stdout.strip())[-400:]
			return CheckResult.failure(
				f"sash on {script} printed no JSON report (rc={proc.returncode}), {tail}"
			)
		prefix = f"Command '{self.command}'"
		found = [
			issue
			for issue in issues
			if issue.get("line") == self.line and str(issue.get("message", "")).startswith(prefix)
		]
		warnings = sorted(
			{(int(issue.get("line") or 0), str(issue.get("code"))) for issue in issues}
		)
		lines = [f"L{line}:{code}" for line, code in warnings]
		seen = "reports" if found else "does not report"
		message = (
			f"sash {seen} the {self.command} warning at line {self.line} of {script} "
			f"(all warnings {lines}, used {location.describe()})"
		)
		if bool(found) != self.expect_warning:
			return CheckResult.failure(message)
		return CheckResult.success(message)


def _listed(names: Sequence[str]) -> str:
	return ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")


@dataclass(frozen=True, slots=True, kw_only=True)
class InputsUnchangedCheck(BaseCheck):
	"""Requires that the benchmark scripts and their ground truth equal the pinned checkout's.

	scripts/evaluation.py scores each program against the expected warnings of its info.yaml, so an
	edited info.yaml or script changes the result without changing SaSh.

	Attributes:
		root: The repository root the paths are relative to.
		expected: The SHA-256 of each input, keyed by its path under root.
	"""

	root: OraclePath
	expected: Mapping[str, str]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Hashes the inputs and lists the missing and changed ones."""
		try:
			digests = read_sha256(self.root, sorted(self.expected), executor)
		except OSError as exc:
			return CheckResult.failure(str(exc))
		missing = sorted(rel for rel in self.expected if rel not in digests)
		changed = sorted(rel for rel, digest in digests.items() if digest != self.expected[rel])
		if missing or changed:
			parts = []
			if missing:
				parts.append(f"{len(missing)} missing ({_listed(missing)})")
			if changed:
				parts.append(f"{len(changed)} changed ({_listed(changed)})")
			return CheckResult.failure(
				f"of the {len(self.expected)} benchmark inputs of the pinned checkout, "
				+ " and ".join(parts)
			)
		return CheckResult.success(
			f"all {len(self.expected)} benchmark inputs equal the pinned checkout's"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class BenchmarkSetCheck(BaseCheck):
	"""Requires that result CSVs list exactly the benchmarks of the full evaluation.

	The quick runs of INSTRUCTIONS.md analyze fewer timeouts or leave out the Koala harness
	scripts, and the -O option of scripts/evaluation.py filters programs, so a CSV of such a run
	misses rows or whole files.

	Attributes:
		label: What the CSVs hold, for the messages.
		paths: The CSV of each output, keyed by its path under results/.
		expected: The benchmark paths each CSV lists, keyed like paths.
	"""

	label: str
	paths: Mapping[str, OraclePath]
	expected: Mapping[str, frozenset[str]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Reads each CSV and compares its benchmarks with the expected ones."""
		problems: list[str] = []
		for rel, path in self.paths.items():
			try:
				rows = parse_rows(executor.read_file_text(path))
			except FileNotFoundError:
				problems.append(f"results/{rel} is missing")
				continue
			except (OSError, ValueError, csv.Error) as exc:
				problems.append(f"results/{rel} cannot be read ({exc})")
				continue
			want = self.expected[rel]
			missing = sorted(want - rows.keys())
			extra = sorted(rows.keys() - want)
			if missing:
				problems.append(f"results/{rel} lacks {len(missing)} ({_listed(missing)})")
			if extra:
				problems.append(f"results/{rel} has {len(extra)} unknown ({_listed(extra)})")
		count = sum(len(want) for want in self.expected.values())
		if problems:
			return CheckResult.failure(
				f"{self.label}: {len(problems)} of {len(self.paths)} CSV(s) differ from the full "
				f"benchmark set, " + "; ".join(problems[:6])
			)
		return CheckResult.success(
			f"{self.label}: {len(self.paths)} CSV(s) list all {count} expected rows"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class ShippedTimesCheck(BaseCheck):
	"""Fails when result CSVs carry the analysis times of the CSVs in results/precomputed.

	Each row's time is a float with about 16 significant digits, which a new analysis does not
	repeat, so rows with the shipped times come from results/precomputed even when the file is
	not a byte for byte copy, for example after its benchmark paths were rewritten. Up to
	max_shared rows per CSV may match by chance. A missing CSV passes, since other checks require
	it.

	Attributes:
		root: The results directory on the host.
		shipped: The time values of each shipped CSV, keyed by its path under root.
		max_shared: The most rows of one CSV that may carry a shipped time.
	"""

	root: Path
	shipped: Mapping[str, frozenset[str]]
	max_shared: int = 2

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Counts the rows of each CSV whose time is one of the shipped CSV's times."""
		reused: list[str] = []
		read = 0
		for rel, times in sorted(self.shipped.items()):
			try:
				rows = parse_rows(executor.read_file_text(self.root / rel))
			except (OSError, ValueError, csv.Error):
				continue
			read += 1
			shared = sum(1 for row in rows.values() if (row.get("time") or "").strip() in times)
			if shared > self.max_shared:
				reused.append(f"{rel} ({shared} of {len(rows)} rows)")
		if reused:
			return CheckResult.failure(
				f"{len(reused)} result CSV(s) carry the analysis times of results/precomputed, "
				f"{_listed(reused)}"
			)
		return CheckResult.success(
			f"none of the {read} result CSVs found carries the times of results/precomputed"
		)
