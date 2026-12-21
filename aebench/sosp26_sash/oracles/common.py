"""Shared constants, CSV helpers and checks for the sosp26_sash oracle."""

from __future__ import annotations

import csv
import hashlib
import io
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder, python_probe

THRESHOLD = 0.95


# The dev image that INSTRUCTIONS.md builds with `docker build --target dev -t sash .`.
IMAGE = "sash"

# The image keeps SaSh's dependencies in the venv that `uv sync --no-install-project` makes in
# /app, which is not on PATH. pyproject.toml requires Python 3.10.
IMAGE_VENV_BIN = "/app/.venv/bin"
PYTHON_MIN_VERSION = (3, 10, 0)

# What SaSh imports (pyproject.toml), then what scripts/evaluation.py, scripts/run_on_dir.py and
# scripts/plots.py import from the dev dependency group.
PYTHON_MODULES = (
	"z3",
	"libdash",
	"shasta",
	"pash_annotations",
	"yaml",
	"jsonschema",
	"numpy",
	"pandas",
	"matplotlib",
	"matplotlib_set_diagrams",
)

# The tools that scripts/eval.sh runs, uv for every experiment, cloc before it starts and git to
# find the repository root.
EVAL_TOOLS = ("uv", "cloc", "git")


def image_python(workspace: OraclePath) -> ToolFinder:
	"""Finds the python3 that imports the evaluation's modules, in the image's venv or elsewhere."""
	return ToolFinder(
		"python3",
		workspace=workspace,
		extra_patterns=(IMAGE_VENV_BIN,),
		probe=python_probe(PYTHON_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
	)


BUGS_DIR = "benchmarks/bugs_and_variants"

# Minimal working example (INSTRUCTIONS.md, Artifact Functional).
MWE_DIR = f"{BUGS_DIR}/sf-access_del_resource"


# Outputs of scripts/eval.sh with default (full-size) parameters
RESULTS_DIR = "results"
MAIN_CSV = "main-eval/results_t60.csv"
KOALA_CSV = "koala-eval/results_t900.csv"
SWEEP_TIMEOUTS = (1, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
# Base symbolic execution, optimistic forking only, full SaSh (eval.sh).
SWEEP_MODES = ("no_opts", "smart_forking", "dfs_on")
FIGURES = ("main-eval.png", "timeout-sweep.png", "koala.png")
PRECOMPUTED_HASHES = "precomputed_sha256.json"
BENCHMARK_INPUTS_REF = "benchmark_inputs.ref.json"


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
	"""Load the observed CSVs (keyed by their relative name) and grade them with ``evaluate``."""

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


def rows_check(name: str, path: Path, evaluate: Callable[[Rows], tuple[bool, str]]) -> RowsCheck:
	return RowsCheck(
		name=name, paths={path.name: path}, evaluate=lambda loaded: evaluate(loaded[path.name])
	)


def agreement(
	observed: Rows,
	reference: Rows,
	verdict: Callable[[dict[str, str] | None], object],
	label: str,
) -> tuple[bool, str]:
	"""Fraction of reference programs whose verdict matches (missing rows disagree)."""
	keys: Sequence[str] = sorted(reference)
	unexpected = sorted(observed.keys() - reference.keys())
	mismatched = [
		k for k in keys if k not in observed or verdict(observed[k]) != verdict(reference[k])
	]
	agree = len(keys) - len(mismatched)
	required = need(len(keys))
	sample = ", ".join(mismatched[:5])
	message = (
		f"{label}: {agree}/{len(keys)} programs agree with the reference "
		f"(need >= {required})" + (f"; e.g. {sample}" if mismatched else "")
	)
	missing = [k for k in keys if k not in observed]
	if missing:
		message += f"; {len(missing)} missing, e.g. {', '.join(missing[:5])}"
	if unexpected:
		message += f"; {len(unexpected)} not in the reference, e.g. {', '.join(unexpected[:5])}"
	return agree >= required and not unexpected, message
