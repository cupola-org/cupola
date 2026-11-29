"""Shared constants, CSV helpers and checks for the sosp26_sash oracle."""

from __future__ import annotations

import csv
import hashlib
import io
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult

THRESHOLD = 0.95


REPO_FILES = (
	"INSTRUCTIONS.md",
	"README.md",
	"Dockerfile",
	"pyproject.toml",
	"uv.lock",
	"scripts/eval.sh",
	"scripts/evaluation.py",
	"scripts/run_on_dir.py",
	"src/sash/main.py",
)

BUGS_DIR = "benchmarks/bugs_and_variants"
KOALA_DIR = "benchmarks/koala"
BUG_PROGRAMS = 61  # "61 real buggy programs" (INSTRUCTIONS.md, Completeness)
BUG_VARIANT_SCRIPTS = 20  # buggy_variant rows in the main eval
KOALA_SCRIPTS = 270  # scripts scanned by run_on_dir.py in the reference run

# Minimal working example (INSTRUCTIONS.md, Artifact Functional).
MWE_DIR = f"{BUGS_DIR}/sf-access_del_resource"
MWE_WARNING = (
	"Command 'mv' expects paths that are directories, but one or more of the "
	"following paths might not be: /storage/sort_tv, workingfolder/"
)


# Outputs of scripts/eval.sh with default (full-size) parameters
RESULTS_DIR = "results"
MAIN_CSV = "main-eval/results_t60.csv"
KOALA_CSV = "koala-eval/results_t900.csv"
SWEEP_TIMEOUTS = (1, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
# Base symbolic execution, optimistic forking only, full SaSh (eval.sh).
SWEEP_MODES = ("no_opts", "smart_forking", "dfs_on")
FIGURES = ("main-eval.png", "timeout-sweep.png", "koala.png")
PRECOMPUTED_HASHES = "precomputed_sha256.json"


def sweep_csv(timeout: int, mode: str) -> str:
	return f"timeout-sweep/results_t{timeout}_{mode}.csv"


def all_result_csvs() -> tuple[str, ...]:
	sweep = tuple(sweep_csv(t, m) for t in SWEEP_TIMEOUTS for m in SWEEP_MODES)
	return (MAIN_CSV, *sweep, KOALA_CSV)


# CSV parsing
Rows = dict[str, dict[str, str]]


def benchmark_key(path: str) -> str:
	"""Strip the machine-specific prefix from a benchmark path."""
	_, sep, rest = path.partition("benchmarks/")
	return f"benchmarks/{rest}" if sep else path


def parse_rows(text: str) -> Rows:
	"""Index a SaSh results CSV by benchmark path."""
	reader = csv.DictReader(io.StringIO(text, newline=""))
	if reader.fieldnames is None or "benchmark" not in reader.fieldnames:
		raise ValueError("CSV has no 'benchmark' column")
	return {benchmark_key(row["benchmark"]): row for row in reader}


def load_ref_rows(ref_dir: Path, rel: str) -> Rows:
	return parse_rows((ref_dir / rel).read_text(encoding="utf-8"))


def _read(executor: RuntimeCheckExecutor, path: Path) -> str:
	return executor.read_file_text(path)


def _load(executor: RuntimeCheckExecutor, path: Path) -> tuple[Rows | None, CheckResult | None]:
	try:
		return parse_rows(_read(executor, path)), None
	except (OSError, ValueError, csv.Error) as exc:
		return None, CheckResult.failure(f"cannot read {path}: {exc}")


def normalized_sha256(text: str) -> str:
	"""sha256 of the text with line endings normalized (csv writes CRLF)."""
	return hashlib.sha256("\n".join(text.splitlines()).encode("utf-8")).hexdigest()


def is_true(value: str | None) -> bool:
	return (value or "").strip() == "True"


def completed(row: dict[str, str] | None) -> bool | None:
	"""A Koala analysis completed iff it neither timed out nor crashed."""
	if row is None:
		return None
	return not is_true(row.get("timed_out")) and not is_true(row.get("crashed"))


def detected_buggy(rows: Rows) -> int:
	return sum(
		1 for r in rows.values() if r.get("kind") == "buggy" and is_true(r.get("detected_all"))
	)


def need(reference: int) -> int:
	"""Minimum count that keeps THRESHOLD of a reference count."""
	return math.ceil(round(reference * THRESHOLD, 6))


# Checks
@dataclass(frozen=True, slots=True, kw_only=True)
class MinFileCountCheck(BaseCheck):
	"""At least ``min_count`` files match ``pattern`` (recursive glob) under ``root``."""

	root: Path
	pattern: str
	min_count: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			found = len(executor.glob(self.root, self.pattern))
		except (OSError, NotImplementedError) as exc:
			return CheckResult.failure(f"cannot glob {self.root}/{self.pattern}: {exc}")
		if found < self.min_count:
			return CheckResult.failure(
				f"{self.root}/{self.pattern}: found {found}, expected >= {self.min_count}"
			)
		return CheckResult.success(
			f"{self.root}/{self.pattern}: {found} files (>= {self.min_count})"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class NotPrecomputedCopyCheck(BaseCheck):
	"""The agent's CSV is not a byte-for-byte copy of the shipped precomputed one."""

	path: Path
	forbidden_sha256: str

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = _read(executor, self.path)
		except OSError as exc:
			return CheckResult.failure(f"cannot read {self.path}: {exc}")
		if normalized_sha256(text) == self.forbidden_sha256:
			return CheckResult.failure(f"{self.path.name} is identical to results/precomputed")
		return CheckResult.success(f"{self.path.name} differs from results/precomputed")


@dataclass(frozen=True, slots=True, kw_only=True)
class RowsCheck(BaseCheck):
	"""Load one observed CSV and grade it with ``evaluate(observed) -> (ok, message)``."""

	path: Path
	evaluate: Callable[[Rows], tuple[bool, str]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		rows, error = _load(executor, self.path)
		if error is not None:
			return error
		assert rows is not None
		ok, message = self.evaluate(rows)
		return CheckResult.success(message) if ok else CheckResult.failure(message)


@dataclass(frozen=True, slots=True, kw_only=True)
class MultiRowsCheck(BaseCheck):
	"""Like RowsCheck, but grades several CSVs together (keyed by their relative name)."""

	paths: dict[str, Path]
	evaluate: Callable[[dict[str, Rows]], tuple[bool, str]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		loaded: dict[str, Rows] = {}
		for name, path in self.paths.items():
			rows, error = _load(executor, path)
			if error is not None:
				return error
			assert rows is not None
			loaded[name] = rows
		ok, message = self.evaluate(loaded)
		return CheckResult.success(message) if ok else CheckResult.failure(message)


def agreement(
	observed: Rows,
	reference: Rows,
	verdict: Callable[[dict[str, str] | None], object],
	label: str,
) -> tuple[bool, str]:
	"""Fraction of reference programs whose verdict matches (missing rows disagree)."""
	keys: Sequence[str] = sorted(reference)
	mismatched = [k for k in keys if verdict(observed.get(k)) != verdict(reference[k])]
	agree = len(keys) - len(mismatched)
	required = need(len(keys))
	sample = ", ".join(mismatched[:5])
	message = (
		f"{label}: {agree}/{len(keys)} programs agree with the reference "
		f"(need >= {required})" + (f"; e.g. {sample}" if mismatched else "")
	)
	return agree >= required, message
