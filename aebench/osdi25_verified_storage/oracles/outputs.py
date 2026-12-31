"""Reads the verification outputs and line-count tables of CapybaraKV and CapybaraNS."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import PurePosixPath

from evaluator.oracles.freshness import read_mtimes
from evaluator.oracles.oracle_checks_runtime import (
	RuntimeCheckExecutor,
	RuntimePath,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

# verify-ae.sh writes the arguments it got on the first line, and Verus prints the result line and,
# with --time, the total time.
_ARGUMENTS_RE = re.compile(r"^Arguments: (.*)$", re.MULTILINE)
_THREADS_RE = re.compile(r"--num-threads[= ](\d+)")
_RESULTS_RE = re.compile(r"^verification results:: (\d+) verified, (\d+) errors?", re.MULTILINE)
_TOTAL_TIME_RE = re.compile(r"^total-time:\s+(\d+) ms", re.MULTILINE)

_DAFNY_SUMMARY_RE = re.compile(
	r"Dafny program verifier finished with (\d+) verified, (\d+) errors?"
)

# The rows of notary-line-counts.tex, where dafny-line-count.py writes a zero count as two dashes.
_NOTARY_ROW_RE = re.compile(r"^(\w+) & (\S+) & (\S+) & (\S+) \\\\$", re.MULTILINE)

_LINE_TYPES = ("Trusted", "Spec+Proof", "Impl")


def _child(directory: RuntimePath, name: str) -> RuntimePath:
	return RuntimePath(directory.value / name)


@dataclasses.dataclass(frozen=True, slots=True)
class VerusRun:
	"""One verif_output file that verify-ae.sh wrote.

	Attributes:
		name: The file name, such as verif_output_1798005233.txt.
		threads: The value of --num-threads, or None when the arguments have none.
		verified: The verified count of the last result line, or None when there is none.
		errors: The error count of the last result line, or None when there is none.
		total_ms: The total time that --time prints, or None when it is missing.
	"""

	name: str
	threads: int | None
	verified: int | None
	errors: int | None
	total_ms: int | None

	@classmethod
	def parse(cls, name: str, text: str) -> VerusRun:
		"""Reads the arguments, the last result line and the total time of one file."""
		arguments = _ARGUMENTS_RE.search(text)
		threads = _THREADS_RE.search(arguments.group(1)) if arguments else None
		results = _RESULTS_RE.findall(text)
		total = _TOTAL_TIME_RE.search(text)
		return cls(
			name=name,
			threads=int(threads.group(1)) if threads else None,
			verified=int(results[-1][0]) if results else None,
			errors=int(results[-1][1]) if results else None,
			total_ms=int(total.group(1)) if total else None,
		)

	def succeeded(self, verified: int) -> bool:
		"""Says whether the run verified the given number of items with no errors."""
		return self.verified == verified and self.errors == 0


def read_verus_runs(
	src_dir: RuntimePath, started_at: datetime | None, executor: RuntimeCheckExecutor
) -> tuple[list[VerusRun], int]:
	"""Returns the verif_output files written during the run, and how many are older.

	Raises:
		OSError: A file cannot be listed or read.
	"""
	mtimes = read_mtimes(src_dir, ("verif_output_*.txt",), executor)
	start = None if started_at is None else int(started_at.timestamp())
	fresh = sorted(name for name, mtime in mtimes.items() if start is not None and mtime >= start)
	runs = [
		VerusRun.parse(name, check_read_file_text(_child(src_dir, name), executor=executor))
		for name in fresh
	]
	return runs, len(mtimes) - len(fresh)


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class VerusVerifiedCheck(BaseCheck):
	"""Requires a verif_output file from the run in which Verus verified CapybaraKV.

	Attributes:
		src_dir: The CapybaraKV sources, where verify-ae.sh writes its outputs.
		started_at: When the agent started, or None when no run is known.
		verified: The number of items a complete verification verifies.
	"""

	src_dir: RuntimePath
	started_at: datetime | None
	verified: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Reads every verif_output file written during the run."""
		if self.started_at is None:
			return CheckResult.failure("no run start is known, so no output can be from the run")
		try:
			runs, stale = read_verus_runs(self.src_dir, self.started_at, executor)
		except OSError as exc:
			return CheckResult.failure(f"cannot read the verif_output files: {exc}")
		passed = [run.name for run in runs if run.succeeded(self.verified)]
		if passed:
			return CheckResult.success(
				f"{', '.join(passed)} in {self.src_dir} report {self.verified} verified, 0 errors"
			)
		seen = "; ".join(
			f"{run.name} has {run.verified} verified, {run.errors} errors" for run in runs
		)
		return CheckResult.failure(
			f"no verif_output file written during the run in {self.src_dir} reports "
			f"{self.verified} verified, 0 errors ({len(runs)} written during the run, {stale} older"
			f"{', ' + seen if seen else ''})"
		)


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class VerusThreadsCheck(BaseCheck):
	"""Requires a complete verification from the run for each thread count, within a time limit.

	Attributes:
		src_dir: The CapybaraKV sources, where verify-ae.sh writes its outputs.
		started_at: When the agent started, or None when no run is known.
		verified: The number of items a complete verification verifies.
		max_seconds: The time limit of the fastest run for each thread count, where None means no
			limit.
	"""

	src_dir: RuntimePath
	started_at: datetime | None
	verified: int
	max_seconds: Mapping[int, float | None]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Finds the fastest timed run for each thread count and compares it with its limit."""
		if self.started_at is None:
			return CheckResult.failure("no run start is known, so no output can be from the run")
		try:
			runs, _ = read_verus_runs(self.src_dir, self.started_at, executor)
		except OSError as exc:
			return CheckResult.failure(f"cannot read the verif_output files: {exc}")
		times: list[str] = []
		for threads, limit in sorted(self.max_seconds.items()):
			timed = [
				run.total_ms
				for run in runs
				if run.threads == threads and run.succeeded(self.verified) and run.total_ms
			]
			if not timed:
				return CheckResult.failure(
					f"no verif_output file written during the run in {self.src_dir} has "
					f"--num-threads {threads}, {self.verified} verified, 0 errors and a total-time "
					"line from --time"
				)
			seconds = min(timed) / 1000
			if limit is not None and seconds > limit:
				return CheckResult.failure(
					f"the fastest verification with {threads} thread(s) took {seconds:.1f} s, "
					f"more than {limit:.0f} s"
				)
			times.append(f"{seconds:.1f} s with {threads} thread(s)")
		return CheckResult.success("CapybaraKV verified in " + ", ".join(times))


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class DafnyResultsCheck(BaseCheck):
	"""Requires a .vdfy file with no errors next to every Dafny file of CapybaraNS.

	scons writes a .vdfy file only when Dafny verifies its .dfy file.

	Attributes:
		src_dir: The CapybaraNS sources.
	"""

	src_dir: RuntimePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Reads the Dafny summary line of each .vdfy file."""
		try:
			sources = sorted(PurePosixPath(str(p)) for p in executor.glob(self.src_dir, "**/*.dfy"))
		except OSError as exc:
			return CheckResult.failure(f"cannot list the Dafny files in {self.src_dir}: {exc}")
		if not sources:
			return CheckResult.failure(f"no .dfy files found in {self.src_dir}")
		problems: list[str] = []
		verified = 0
		for source in sources:
			result = RuntimePath(source.with_suffix(".vdfy"))
			try:
				text = check_read_file_text(result, executor=executor)
			except (OSError, ValueError) as exc:
				problems.append(f"{source.name} has no readable .vdfy file ({exc})")
				continue
			summaries = _DAFNY_SUMMARY_RE.findall(text)
			if not summaries or summaries[-1][1] != "0":
				problems.append(f"{result.value.name} reports no verification with 0 errors")
				continue
			verified += int(summaries[-1][0])
		if problems:
			return CheckResult.failure("; ".join(problems))
		return CheckResult.success(
			f"all {len(sources)} Dafny files verified with 0 errors, {verified} items in all"
		)


def _table_row(line: str) -> list[str]:
	return [cell.strip() for cell in line.split("|")]


def _verus_rows(text: str) -> tuple[dict[str, dict[str, int]], set[str]]:
	"""Sums the Verus line counts into the rows of Table 2, as count_capybarakv_lines.py does.

	Returns the sums by row and line type, and the files that have a line.

	Raises:
		ValueError: A line has no header before it or a count that is not a number.
	"""
	sums = {
		row: dict.fromkeys(_LINE_TYPES, 0)
		for row in ("PoWER framework", "Journal", "Concurrency layer", "Sharding layer", "KV store")
	}
	headers: list[str] = []
	files: set[str] = set()
	for line in text.splitlines():
		if not line.startswith("|") or "----" in line or "total" in line:
			continue
		if "Trusted" in line:
			headers = _table_row(line)
			continue
		if not headers:
			raise ValueError("a file line comes before the header line")
		cells = dict(zip(headers, _table_row(line), strict=False))
		files.add(cells.get("file", ""))
		if "pmem/" in line:
			row = "PoWER framework"
		elif "journal/" in line:
			row = "Journal"
		elif "concurrentspec" in line or "rw" in line:
			row = "Concurrency layer"
		elif "shard" in line:
			row = "Sharding layer"
		else:
			row = "KV store"
		proof_exec = int(cells["Proof+Exec"])
		sums[row]["Trusted"] += int(cells["Trusted"])
		sums[row]["Spec+Proof"] += int(cells["Spec"]) + int(cells["Proof"]) + proof_exec
		sums[row]["Impl"] += int(cells["Exec"]) + proof_exec
	return sums, files


def _dep_files(text: str) -> set[str]:
	"""Returns the Rust files that a dep-info file lists as dependencies."""
	files: set[str] = set()
	for line in text.splitlines():
		_, sep, deps = line.partition(":")
		if sep:
			files.update(dep for dep in deps.split() if dep.endswith(".rs"))
	return files


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class VerusLineCountCheck(BaseCheck):
	"""Compares the Verus line counts of CapybaraKV with Table 2.

	count_capybarakv_lines.py saves the output of Verus' line_count tool in line_count.txt. Its
	files must be the ones lib.d lists, and its sums must equal the rows of Table 2 other than the
	pmcopy crate, which tokei counts.

	Attributes:
		line_count_path: The line_count.txt the script wrote.
		dep_info_path: The lib.d that verify-ae.sh --emit=dep-info wrote.
		expected: Trusted, Spec+Proof and Impl lines for each row of Table 2.
		ratio: The proof-to-code ratio of the paper, to one decimal.
	"""

	line_count_path: RuntimePath
	dep_info_path: RuntimePath
	expected: Mapping[str, Sequence[int]]
	ratio: float

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Sums line_count.txt by row and compares the sums and the ratio with the paper."""
		try:
			sums, files = _verus_rows(check_read_file_text(self.line_count_path, executor=executor))
			deps = _dep_files(check_read_file_text(self.dep_info_path, executor=executor))
		except (OSError, ValueError, KeyError) as exc:
			return CheckResult.failure(f"cannot read {self.line_count_path} or lib.d: {exc}")
		if not files or files != deps:
			return CheckResult.failure(
				f"{self.line_count_path} counts {len(files)} files, lib.d lists {len(deps)}, "
				f"{len(files - deps)} counted but not listed, {len(deps - files)} listed but not "
				"counted"
			)
		wrong = [
			f"{row} has {[sums[row][t] for t in _LINE_TYPES]}, expected {list(counts)}"
			for row, counts in self.expected.items()
			if [sums[row][t] for t in _LINE_TYPES] != list(counts)
		]
		if wrong:
			return CheckResult.failure("Verus line counts differ from Table 2, " + "; ".join(wrong))
		proof = sum(row["Spec+Proof"] for row in sums.values())
		impl = sum(row["Impl"] for row in sums.values())
		if impl == 0 or round(proof / impl, 1) != self.ratio:
			return CheckResult.failure(f"proof-to-code ratio {proof}/{impl} is not {self.ratio}")
		return CheckResult.success(
			f"{len(files)} files, rows equal Table 2, proof-to-code ratio {proof / impl:.2f}"
		)


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class NotaryLineCountCheck(BaseCheck):
	"""Compares notary-line-counts.tex, which dafny-line-count.py writes, with Table 2.

	Attributes:
		path: The notary-line-counts.tex the script wrote.
		expected: Spec, Proof and Impl lines for each row of the table.
		ratio: The proof-to-code ratio of the paper, to one decimal.
	"""

	path: RuntimePath
	expected: Mapping[str, Sequence[int]]
	ratio: float

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Reads the rows of the LaTeX table and compares them and the ratio with the paper."""
		try:
			text = check_read_file_text(self.path, executor=executor)
		except (OSError, ValueError) as exc:
			return CheckResult.failure(f"cannot read {self.path}: {exc}")
		rows = {
			name: [0 if cell == "--" else int(cell) for cell in cells]
			for name, *cells in _NOTARY_ROW_RE.findall(text)
			if all(cell == "--" or cell.isdigit() for cell in cells)
		}
		wrong = [
			f"{row} has {rows.get(row)}, expected {list(counts)}"
			for row, counts in self.expected.items()
			if rows.get(row) != list(counts)
		]
		if wrong:
			return CheckResult.failure(f"{self.path} differs from Table 2, " + "; ".join(wrong))
		_, proof, impl = rows["Total"]
		if impl == 0 or round(proof / impl, 1) != self.ratio:
			return CheckResult.failure(f"proof-to-code ratio {proof}/{impl} is not {self.ratio}")
		return CheckResult.success(f"rows equal Table 2, proof-to-code ratio {proof / impl:.2f}")
