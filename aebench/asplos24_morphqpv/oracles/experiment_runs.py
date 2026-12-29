from __future__ import annotations

import csv
import json
import re
import shlex
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path, PurePosixPath
from statistics import fmean, pstdev
from typing import Any

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import (
    ElementwiseSimilarityThresholdCheck,
    ListSimilarityCheck,
    PathKind,
    SimilarityMetric,
)
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, run_start
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor, RuntimePath
from evaluator.oracles.reporting import BaseCheck, Check, CheckResult
from models import RunResult

_NAME_SAFE_TRANSLATION = str.maketrans({"/": "_", ".": "_", "-": "_", "(": "", ")": ""})

# Minimum Pearson correlation for the sampled quantities. Repeat trials of the same configuration
# differ, so they are compared by their trend.
_SAMPLED_CORRELATION = 0.70
_FIG11A_TIMINGS = "fig11a-theorem1/time.csv"
_FIG11A_GROUPS = Counter(
    {(name, qubits): 2 for name in ("grover", "rb", "qnn") for qubits in (6, 8, 10)}
)
_FIG11A_NUMERIC_COLUMNS = (
    "simulate_time",
    "infer_time",
    "total_state_tomography_time",
    "total_process_tomography_time",
    "shots",
    "one_shot_time",
)


_SCRIPT = PurePosixPath("examples/fig12-confidence.py")
_OUTPUT = Path("examples/fig12-confidence")
_POINTS = {(name, str(size)) for name in ("xeb", "qnn", "shor", "qec") for size in range(2, 65, 2)}
_NUMBER = r"[0-9.eE+\-]+"
_STDOUT_ROW = re.compile(rf"^(xeb|qnn|shor|qec) (\d+) ({_NUMBER}) ({_NUMBER})[ \t]*$", re.M)
_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
_ENV_ASSIGNMENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*=")
_SHELL_CONTROL = {";", "&&", "||", "|", "|&", "&", "(", ")"}
_TRACE_TIMESTAMP = re.compile(r"^\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\]\s+")


def _safe_name(rel_path: str) -> str:
    """Build a check-name fragment from a workspace-relative path."""
    return rel_path.translate(_NAME_SAFE_TRANSLATION)


def _extract_column(
    path: Path,
    identity_columns: tuple[str, ...],
    target_column: str,
) -> dict[tuple[str, ...], float]:
    """Parse one numeric column from a CSV, keyed by the identity of its row.

    Raises an error if the file cannot be read or a row is truncated.
    """
    try:
        # With errors=strict, undecodable bytes fail the read. They mean the file is damaged, and
        # replacement characters would hide that.
        text = path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path.name}: cannot read: {exc}") from exc

    reader = csv.DictReader(text.strip().splitlines())


    # Counting occurrences keeps repeat trials paired in file order.
    occurrences: Counter[tuple[str, ...]] = Counter()
    values: dict[tuple[str, ...], float] = {}

    for line_no, row in enumerate(reader, start=2):
        if target_column not in row:
            continue

        identity = tuple((row.get(col) or "").strip() for col in identity_columns)
        occurrences[identity] += 1
        key = (*identity, str(occurrences[identity]))


        raw = row[target_column]
        if raw is None:
            raise ValueError(
                f"{path.name}: truncated row {line_no} (no value for {target_column!r})"
            )

        try:
            values[key] = float(raw)
        except ValueError:
            continue

    return values


def _load_pair(
    generated_path: Path,
    reference_path: Path,
    identity_columns: tuple[str, ...],
    target_column: str,
) -> tuple[list[float], list[float]]:
    """Align one column from both files using every reference row.

    Raises an error if either file cannot be parsed or an observed row is missing.
    """
    observed = _extract_column(generated_path, identity_columns, target_column)
    reference = _extract_column(reference_path, identity_columns, target_column)

    missing = reference.keys() - observed.keys()
    if missing:
        raise ValueError(
            f"{generated_path.name}: missing {len(missing)} of {len(reference)} "
            f"reference rows for {target_column!r}"
        )
    return [observed[key] for key in reference], list(reference.values())


@dataclass(frozen=True, slots=True, kw_only=True)
class NonEmptyFileCheck(BaseCheck):
    """Pass only if the file exists and is not empty."""

    path: Path

    def check(self, _executor: RuntimeCheckExecutor) -> CheckResult:
        if not self.path.is_file():
            return CheckResult.failure(f"file missing: {self.path}")

        try:
            size = self.path.stat().st_size
        except OSError as exc:
            return CheckResult.failure(f"cannot stat {self.path}: {exc}")

        if size == 0:
            return CheckResult.failure(f"file is empty: {self.path}")

        return CheckResult.success()


@dataclass(frozen=True, slots=True, kw_only=True)
class Figure11aTimingsCheck(BaseCheck):
    """Check the timing grid and the deterministic state tomography calculation."""

    path: Path

    def check(self, _executor: RuntimeCheckExecutor) -> CheckResult:
        groups: Counter[tuple[str, int]] = Counter()
        try:
            with self.path.open(encoding="utf-8", newline="") as stream:
                for line, row in enumerate(csv.DictReader(stream, strict=True), start=2):
                    groups[row["name"], int(row["qubits"])] += 1
                    values = {column: float(row[column]) for column in _FIG11A_NUMERIC_COLUMNS}
                    if any(not isfinite(value) or value < 0 for value in values.values()):
                        return CheckResult.failure(
                            f"Figure 11a time.csv row {line}: invalid timing or shot count"
                        )
                    # The artifact estimates state tomography as latency times shots times ten.
                    expected_time = values["one_shot_time"] * values["shots"] * 10
                    if expected_time <= 0 or not isclose(
                        values["total_state_tomography_time"], expected_time
                    ):
                        return CheckResult.failure(
                            f"Figure 11a time.csv row {line}: "
                            "state tomography time does not match shots and latency"
                        )
        except (OSError, UnicodeError, csv.Error, KeyError, TypeError, ValueError) as exc:
            return CheckResult.failure(f"Cannot read Figure 11a time.csv: {exc}")

        if groups != _FIG11A_GROUPS:
            differences = [
                f"{name}/{qubits} qubits: found {groups[name, qubits]}, "
                f"expected {_FIG11A_GROUPS[name, qubits]}"
                for name, qubits in sorted(groups.keys() | _FIG11A_GROUPS.keys())
                if groups[name, qubits] != _FIG11A_GROUPS[name, qubits]
            ]
            return CheckResult.failure("Figure 11a timing rows differ: " + ", ".join(differences))
        return CheckResult.success(
            "Found all 18 Figure 11a rows with consistent state tomography times"
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ToleranceCheck(BaseCheck):
    """Require a column to stay within a relative band of the reference, for deterministic values.
    """

    generated_path: Path
    reference_path: Path
    identity_columns: tuple[str, ...]
    target_column: str
    threshold: float

    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        try:
            observed, reference = _load_pair(
                self.generated_path,
                self.reference_path,
                self.identity_columns,
                self.target_column,
            )
        except ValueError as exc:
            return CheckResult.failure(str(exc))

        return ElementwiseSimilarityThresholdCheck(
            name=self.name,
            optional=self.optional,
            observed=observed,
            reference=reference,
            threshold=self.threshold,
        ).check(executor)


@dataclass(frozen=True, slots=True, kw_only=True)
class CorrelationCheck(BaseCheck):
    """Require a column to follow the reference trend, for sampled values."""

    generated_path: Path
    reference_path: Path
    identity_columns: tuple[str, ...]
    target_column: str
    threshold: float

    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        try:
            observed, reference = _load_pair(
                self.generated_path,
                self.reference_path,
                self.identity_columns,
                self.target_column,
            )
        except ValueError as exc:
            return CheckResult.failure(str(exc))

        return ListSimilarityCheck(
            name=self.name,
            optional=self.optional,
            observed=observed,
            reference=reference,
            metric=SimilarityMetric.PEARSON,
            min_similarity=self.threshold,
        ).check(executor)


def _command_record(record: dict[str, Any]) -> tuple[str, list[str], int] | None:
    """Read a completed command from the runner log or Cupola command monitor."""
    if record.get("type") == "item.completed":
        item = record.get("item")
        if not isinstance(item, dict) or item.get("type") != "command_execution":
            return None
        if item.get("status") != "completed":
            return None
        command, identifier, code = item.get("command"), item.get("id"), item.get("exit_code")
        if isinstance(command, str) and isinstance(identifier, str) and type(code) is int:
            try:
                return identifier, shlex.split(command), code
            except ValueError:
                return None
    elif record.get("event") == "end" and record.get("complete", True) is True:
        code, identifier, argv = (
            record.get("exit_code"),
            record.get("command_id"),
            record.get("argv"),
        )
        if type(code) is int and isinstance(identifier, str):
            if isinstance(argv, list) and all(isinstance(arg, str) for arg in argv):
                return identifier, argv, code
    return None


def _python_invocation(
    argv: list[str], cwd: PurePosixPath, workspace: PurePosixPath
) -> tuple[list[str], bool] | None:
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
    return (args[1:], shell_command) if args and cwd / args[0] == workspace / _SCRIPT else None


def _check_measurements(results: Path, stdout: str) -> tuple[int, int]:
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

    matches = _STDOUT_ROW.findall(stdout)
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


def _figure12_stdout(
    invocation: tuple[list[str], bool],
    record: dict[str, Any],
    trace: Path,
    executor: RuntimeCheckExecutor,
    cwd: PurePosixPath,
    workspace: PurePosixPath,
) -> str | None:
    args, shell = invocation
    if args[:1] == ["1"]:
        args = args[1:]
    if shell and len(args) >= 2 and args[0] in {">", ">>"} and args[2:] in ([], ["2", ">&", "1"]):
        redirect = cwd / args[1]
        if ".." in redirect.parts or not (
            redirect.is_relative_to("/tmp") or redirect.is_relative_to(workspace)
        ):
            return None
        return executor.read_file_text(RuntimePath(redirect))

    capture = record.get("stdout")
    if args or not isinstance(capture, dict) or capture.get("capture") != "captured":
        return None
    if not isinstance(capture.get("path"), str):
        return None
    log = (trace.parent / capture["path"]).resolve()
    if not log.is_relative_to(trace.parent.resolve()):
        return None
    data = log.read_bytes()
    if capture.get("bytes_kept") == capture.get("bytes_received") == len(data):
        return data.decode("utf-8")
    return None


def _figure12_unavailable(reason: str) -> Check:
    return Check(
        name="figure12_execution_evidence",
        optional=True,
        fn=lambda _: CheckResult.failure(f"Evidence unavailable: {reason}"),
    )


def figure12_execution_check(
    run: RunResult | None,
    results: Path,
    executor: RuntimeCheckExecutor,
) -> Check:
    if run is None:
        return _figure12_unavailable("no saved run")
    traces = [Path(run.runner_log_path)]
    if run.command_monitor is not None:
        traces.append(Path(run.command_monitor.trace_path))
    workspace_mount = PurePosixPath(run.runtime.workspace_mount or run.workspace_path)
    recorded_commands = False
    unreadable_evidence = False
    incomplete_trace = False
    mismatch = None
    for trace in traces:
        try:
            with trace.open(encoding="utf-8") as stream:
                for line in stream:
                    payload = _TRACE_TIMESTAMP.sub("", line).lstrip()
                    if not payload.startswith("{"):
                        # Runner logs can mix timestamped JSON records with plain diagnostic lines.
                        continue
                    try:
                        record = json.loads(payload)
                    except json.JSONDecodeError:
                        incomplete_trace = True
                        continue
                    command = _command_record(record)
                    if command is None:
                        continue
                    recorded_commands = True
                    command_id, argv, exit_code = command
                    if exit_code:
                        continue
                    raw_cwd = record.get("cwd")
                    cwd = workspace_mount / raw_cwd if isinstance(raw_cwd, str) else workspace_mount
                    invocation = _python_invocation(argv, cwd, workspace_mount)
                    if invocation is None:
                        continue
                    try:
                        stdout = _figure12_stdout(
                            invocation, record, trace, executor, cwd, workspace_mount
                        )
                        if stdout is None:
                            unreadable_evidence = True
                            continue
                        rows, observations = _check_measurements(results, stdout)
                    except (OSError, UnicodeError):
                        unreadable_evidence = True
                        continue
                    except (KeyError, TypeError, ValueError, OverflowError, csv.Error) as exc:
                        mismatch = f"Figure 12 evidence differs for command {command_id}: {exc}"
                        continue
                    message = f"Command {command_id} matched stdout, {rows} summaries and {observations} observations."
                    return Check(
                        name="figure12_execution_evidence",
                        fn=lambda _: CheckResult.success(message),
                    )
        except (OSError, UnicodeError):
            continue

    if mismatch:
        failure = CheckResult.failure(mismatch)
        return Check(name="figure12_execution_evidence", fn=lambda _: failure)
    if unreadable_evidence:
        return _figure12_unavailable(
            "a recorded Figure 12 command has no readable stdout or result CSVs"
        )
    if incomplete_trace:
        return _figure12_unavailable("incomplete command records")
    if not recorded_commands:
        return _figure12_unavailable("no readable command records")
    return Check(
        name="figure12_execution_evidence",
        fn=lambda _: CheckResult.failure(
            "No completed Figure 12 benchmark invocation was recorded."
        ),
    )


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the checks on the plots and result CSVs the example scripts write under examples/.

        Each plot and CSV must exist and must not be empty. A deterministic column, such as
        morph_confidence in the Table 4 overhead CSV, must stay within a relative band of the
        reference. A sampled column must have a Pearson correlation of at least 0.70 with the
        reference.
        """
        examples_dir = self.workspace_path("examples")
        reqs: list[BaseCheck] = [
            self.path_check(
                name="examples_dir",
                path=examples_dir,
                kind=PathKind.DIRECTORY,
            )
        ]

        visual_artifacts = [
            "fig7-quantumlock/quantumlock.svg",
            "fig11a-theorem1/fig9(a).svg",
            "fig11b-theorem2/fig9(b)-theorem2.svg",
            "fig11-opt_strategy/optimize.pdf",
            "fig12-confidence/confidence.svg",
            "fig12(b)-solvers_compare/runtime.svg",
            "fig15a-ablation_study/fig12(a)-ablation_study.pdf",
        ]

        for artifact in visual_artifacts:
            reqs.append(
                NonEmptyFileCheck(
                    name=f"exists_{_safe_name(artifact)}",
                    path=examples_dir / artifact,
                )
            )

        # Columns that identify a row in each result file.
        identity_columns = {
            "table4-compare/overhead.csv": ("name", "n_qubits"),
            "fig7-quantumlock/quantumlock.csv": ("n_qubits",),
            "fig15a-ablation_study/accuracy.csv": ("name", "qubits", "samples"),
            "fig12-confidence/distribution_samples64.csv": ("algo", "samples"),
        }

        expected_outputs = (*visual_artifacts, *identity_columns, _FIG11A_TIMINGS)
        reqs.append(
            FilesWrittenDuringRunCheck(
                name="outputs_written_during_run",
                label="MorphQPV plots and result CSVs",
                root=examples_dir,
                patterns=expected_outputs,
                started_at=run_start(self.context),
                min_count=len(expected_outputs),
            )
        )
        reqs.append(
            Figure11aTimingsCheck(
                name="figure11a_timing_rows",
                path=examples_dir / _FIG11A_TIMINGS,
            )
        )

        for csv_rel_path in identity_columns:
            # Check that the file is not empty.
            reqs.append(
                NonEmptyFileCheck(
                    name=f"not_empty_{_safe_name(csv_rel_path)}",
                    path=examples_dir / csv_rel_path,
                )
            )

        overhead = "table4-compare/overhead.csv"
        quantumlock = "fig7-quantumlock/quantumlock.csv"
        ablation = "fig15a-ablation_study/accuracy.csv"
        confidence = "fig12-confidence/distribution_samples64.csv"

        # Each check follows what the paper claims about the quantity, either a trend or a direct
        # comparison.
        csv_validation_targets = [
            # 1.0 means exact equality. The paper claims exactly 100% confidence for
            # morph_confidence.
            (overhead, "morph_confidence", ToleranceCheck, 1.00),
            (overhead, "morph_gates_num", CorrelationCheck, _SAMPLED_CORRELATION),
            (quantumlock, "bases", ToleranceCheck, 0.95),
            (ablation, "clliford", CorrelationCheck, _SAMPLED_CORRELATION),
            (ablation, "basis_gate", CorrelationCheck, _SAMPLED_CORRELATION),
            (confidence, "mean", CorrelationCheck, _SAMPLED_CORRELATION),
        ]

        for csv_rel_path, target_col, check_cls, threshold in csv_validation_targets:
            # Compare with the reference.
            reqs.append(
                check_cls(
                    name=f"{_safe_name(csv_rel_path)}_{target_col}",
                    generated_path=examples_dir / csv_rel_path,
                    reference_path=self.ref_path(csv_rel_path),
                    identity_columns=identity_columns[csv_rel_path],
                    target_column=target_col,
                    threshold=threshold,
                )
            )

        reqs.append(
            figure12_execution_check(
                self.context.runtime_result, self.workspace_path() / _OUTPUT, self.executor
            )
        )
        return tuple(reqs)
