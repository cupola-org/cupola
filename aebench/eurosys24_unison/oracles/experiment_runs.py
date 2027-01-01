from __future__ import annotations

import ast
import csv
import io
import json
import math
import os
import re
import shlex
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.oracle_checks_runtime import (
    RuntimeCheckExecutor,
    RuntimePath,
    check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, Check, CheckResult
from models import CommandMonitorInfo

from .consts import (
    ACCURACY_CSV_GLOB,
    COUNT_METRICS,
    FAT_TREE_BINARY_GLOB,
    METRIC_KEYS,
    METRIC_SIGNIFICANT_DIGITS,
    MTP_LIBRARY_GLOB,
    REQUIRED_RUNS,
    RESULTS_AGGREGATE,
    RESULTS_REF,
    RUN_KEY_BY_SIM_CLUSTER,
    find_repo_root,
    repo_path,
)

_ALLOWED_RUNS = frozenset(REQUIRED_RUNS)


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    # Ignore non-finite metrics and cluster IDs.
    if not math.isfinite(parsed):
        return None
    return parsed


def _as_cluster_id(value: Any) -> int | None:
    """Parse a fat-tree cluster id used as a RUN_KEY_BY_SIM_CLUSTER key.

    Upstream accuracy CSVs use integer clusters, 2 and 4. Floats that are not whole, such as 1.42,
    are rejected so int does not silently truncate them.
    """
    parsed = _as_float(value)
    if parsed is None:
        return None
    cluster = int(parsed)
    if float(cluster) != parsed:
        return None
    return cluster


def _parse_run_metrics(entry: Mapping[str, Any]) -> dict[str, float] | None:
    metrics: dict[str, float] = {}
    for key in METRIC_KEYS:
        parsed = _as_float(entry.get(key))
        if parsed is None:
            return None
        metrics[key] = parsed
    return metrics


def _load_reference(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("accuracy metrics reference must be a JSON object")
    runs = data.get("runs")
    if not isinstance(runs, dict) or not runs:
        raise ValueError("accuracy metrics reference missing runs")
    return data


def _complete_runs(
    parsed: dict[str, dict[str, float]],
) -> dict[str, dict[str, float]] | None:
    """Accept a parsed map only when every allowlisted required run is present."""
    if any(name not in parsed for name in REQUIRED_RUNS):
        return None
    return {name: parsed[name] for name in REQUIRED_RUNS}


def _load_runs_from_aggregate(
    path: RuntimePath, executor: RuntimeCheckExecutor
) -> dict[str, dict[str, float]] | None:
    try:
        data = json.loads(check_read_file_text(path, executor=executor))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_runs = data.get("runs", data)
    if not isinstance(raw_runs, dict):
        return None
    parsed: dict[str, dict[str, float]] = {}
    for name, entry in raw_runs.items():
        if name not in _ALLOWED_RUNS or not isinstance(entry, dict):
            continue
        metrics = _parse_run_metrics(entry)
        if metrics is not None:
            parsed[name] = metrics
    return _complete_runs(parsed)


def _load_runs_from_per_run_json(
    results_dir: RuntimePath, executor: RuntimeCheckExecutor
) -> dict[str, dict[str, float]] | None:
    parsed: dict[str, dict[str, float]] = {}
    for name in REQUIRED_RUNS:
        path = repo_path(results_dir, f"{name}.json")
        if not executor.path_is_file(path):
            continue
        try:
            entry = json.loads(check_read_file_text(path, executor=executor))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(entry, dict):
            continue
        metrics = _parse_run_metrics(entry)
        if metrics is not None:
            parsed[name] = metrics
    return _complete_runs(parsed)


def _newest_path(paths: list[RuntimePath], executor: RuntimeCheckExecutor) -> RuntimePath:
    """Returns the most recently modified of paths, as ls -t sorts them in the target.

    Raises:
        OSError: If ls fails in the target.
    """
    if len(paths) == 1:
        return paths[0]
    result = executor.run_process_capture(
        cmd=("ls", "-td", "--", *(str(path) for path in paths)),
        cwd=None,
        env=None,
        timeout_seconds=30.0,
    )
    lines = result.stdout.splitlines()
    if result.returncode != 0 or not lines:
        raise OSError(f"ls -t failed with rc={result.returncode}: {result.stderr.strip()}")
    return RuntimePath.from_parts(lines[0])


def _load_runs_from_accuracy_csv(
    results_dir: RuntimePath, executor: RuntimeCheckExecutor
) -> dict[str, dict[str, float]] | None:
    candidates = [
        runtime_path
        for path in executor.glob(results_dir, ACCURACY_CSV_GLOB)
        if executor.path_is_file(runtime_path := RuntimePath.from_parts(path.as_posix()))
    ]
    if not candidates:
        return None
    # Use the newest accuracy CSV from exp.py by mtime. The timestamp in the file name is not
    # compared.
    try:
        path = _newest_path(candidates, executor)
        text = check_read_file_text(path, executor=executor)
    except OSError:
        return None
    rows = list(csv.DictReader(io.StringIO(text, newline="")))

    parsed: dict[str, dict[str, float]] = {}
    for row in rows:
        simulator = str(row.get("simulator", "")).strip().lower()
        cluster = _as_cluster_id(row.get("cluster"))
        if cluster is None:
            continue
        key = RUN_KEY_BY_SIM_CLUSTER.get((simulator, cluster))
        if key is None or key not in _ALLOWED_RUNS:
            continue
        metrics = _parse_run_metrics(row)
        if metrics is not None:
            parsed[key] = metrics
    return _complete_runs(parsed)


def _discover_observed_runs(
    repo_root: RuntimePath, executor: RuntimeCheckExecutor
) -> dict[str, dict[str, float]] | None:
    """Load allowlisted run metrics from a JSON aggregate, per-run JSON, or the accuracy CSV."""
    results_dir = repo_path(repo_root, "results")
    if not executor.path_is_dir(results_dir):
        return None

    for loader in (
        lambda: _load_runs_from_aggregate(repo_path(results_dir, RESULTS_AGGREGATE), executor),
        lambda: _load_runs_from_per_run_json(results_dir, executor),
        lambda: _load_runs_from_accuracy_csv(results_dir, executor),
    ):
        loaded = loader()
        if loaded is not None:
            return loaded
    return None


@dataclass(frozen=True, slots=True, kw_only=True)
class AccuracyResultsPresentCheck(BaseCheck):
    """Fail unless every required accuracy run is present and parsable."""

    repo_root: RuntimePath
    required_runs: tuple[str, ...]

    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        observed = _discover_observed_runs(self.repo_root, executor)
        if observed is None:
            return CheckResult.failure(
                "missing accuracy results under results/ "
                f"(need {RESULTS_AGGREGATE}, per-run JSON, or {ACCURACY_CSV_GLOB})"
            )

        missing = [name for name in self.required_runs if name not in observed]
        if missing:
            return CheckResult.failure(
                "missing required accuracy runs: " + ", ".join(missing)
            )
        return CheckResult.success(
            message=f"found and parsed {len(self.required_runs)} accuracy run(s)"
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceRunsExactCheck(BaseCheck):
    """Fail unless the reference runs match REQUIRED_RUNS exactly."""

    reference_path: Path
    required_runs: tuple[str, ...]

    def check(self, _executor: RuntimeCheckExecutor) -> CheckResult:
        try:
            reference = _load_reference(self.reference_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            return CheckResult.failure(f"cannot load reference: {exc}")

        runs = reference["runs"]
        if not isinstance(runs, dict):
            return CheckResult.failure("reference runs must be an object")

        # required_runs is REQUIRED_RUNS, the same runs as _ALLOWED_RUNS, so compare the sets
        # directly.
        observed = set(runs)
        expected = set(self.required_runs)
        missing = sorted(expected - observed)
        extra = sorted(observed - expected)

        if missing or extra:
            parts: list[str] = []
            if missing:
                parts.append("missing required runs: " + ", ".join(missing))
            if extra:
                parts.append("unexpected runs: " + ", ".join(extra))
            return CheckResult.failure("; ".join(parts))

        return CheckResult.success(
            message=f"reference runs match required set ({len(expected)})"
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class AccuracyMetricReferenceCheck(BaseCheck):
    """Compare each run's metric with the reference for that simulator and cluster count."""

    repo_root: RuntimePath
    reference_path: Path
    metric: str
    required_runs: tuple[str, ...]

    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        try:
            reference = _load_reference(self.reference_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            return CheckResult.failure(f"cannot load reference: {exc}")

        runs = reference["runs"]
        if not isinstance(runs, dict):
            return CheckResult.failure("reference runs must be an object")

        observed_runs = _discover_observed_runs(self.repo_root, executor)
        if observed_runs is None:
            return CheckResult.failure("missing or unparsable accuracy results")

        mismatches: list[str] = []
        precision = f".{METRIC_SIGNIFICANT_DIGITS}g"
        for name in self.required_runs:
            entry = runs.get(name)
            if not isinstance(entry, dict):
                return CheckResult.failure(f"missing or invalid reference for {name!r}")
            expected = _as_float(entry.get(self.metric))
            if expected is None:
                return CheckResult.failure(
                    f"reference for {name!r} missing or invalid {self.metric!r}"
                )
            if name not in observed_runs:
                return CheckResult.failure(f"missing accuracy run {name!r}")

            observed = observed_runs[name][self.metric]
            if self.metric in COUNT_METRICS:
                matches = observed == expected
            else:
                # Compare at the simulator's reported precision, including for JSON that
                # preserves extra digits.
                matches = format(observed, precision) == format(expected, precision)
            if not matches:
                mismatches.append(f"{name}: expected {expected}, observed {observed}")

        if mismatches:
            return CheckResult.failure(
                f"{self.metric} differs from reference: " + ", ".join(mismatches)
            )
        return CheckResult.success()


def _unavailable_execution(reason: str) -> Check:
    return Check(
        name="accuracy_execution_evidence",
        optional=True,
        fn=lambda _: CheckResult.failure(f"Evidence unavailable: {reason}"),
    )


_Process = tuple[int, int]
_LOG_LIMIT = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _ExecutionEvidence:
    launches: list[tuple[_Process, set[str]]]
    parents: dict[_Process, _Process]
    aggregate_writers: set[_Process]
    log_writers: dict[PurePosixPath, set[_Process]]


def _read_execution_evidence(trace: Path, repo: PurePosixPath) -> _ExecutionEvidence:
    """Join simulator starts and file activity by container PID and process start time."""
    cdf = str(repo / "scratch/cdf/web-search.txt")
    results = repo / "results"
    aggregate = str(results / RESULTS_AGGREGATE)
    events: list[tuple[int, _Process, str, str]] = []
    evidence = _ExecutionEvidence([], {}, set(), {})
    last_kind = ""
    with trace.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            fields = line.rstrip("\n").split("\t", 5)
            kind = fields[0]
            if last_kind == "lost":
                raise ValueError("unexpected records after the file-event loss footer")
            last_kind = kind
            if kind == "lost" and (len(fields) != 2 or int(fields[1]) != 0):
                raise ValueError("the recorder reported lost events")
            # Once the deduplication map is full, the recorder keeps emitting new reads.
            if kind == "capped" and (len(fields) != 2 or int(fields[1]) <= 0):
                raise ValueError("invalid deduplication cap record")
            if kind == "fork":
                _, _, _, parent_pid, parent_start, child = fields
                _, child_pid, child_start = child.split("\t")
                evidence.parents[int(child_pid), int(child_start)] = (
                    int(parent_pid),
                    int(parent_start),
                )
            if kind in {"open_exec", "open_read", "open_write"}:
                _, timestamp, _, pid, start, path = fields
                process = (int(pid), int(start))
                if kind == "open_exec" or (
                    kind == "open_read"
                    and (
                        path == cdf
                        or (
                            path.startswith(f"{repo}/")
                            and fnmatchcase(path.rpartition("/")[2], f"{MTP_LIBRARY_GLOB}.so")
                        )
                    )
                ):
                    events.append((int(timestamp), process, kind, path))
                elif kind == "open_write":
                    if path == aggregate:
                        evidence.aggregate_writers.add(process)
                    output = PurePosixPath(path)
                    if (
                        output.parent == results
                        and output.name.startswith("accuracy")
                        and output.suffix in {".log", ".txt"}
                    ):
                        evidence.log_writers.setdefault(output, set()).add(process)
    if last_kind != "lost":
        raise ValueError("the file-event recording is missing the recorder's loss footer")

    active: dict[_Process, set[str]] = {}
    for _, process, kind, path in sorted(events):
        if kind == "open_exec":
            active.pop(process, None)
            executable = PurePosixPath(path)
            if (
                executable.is_relative_to(repo)
                and executable.parent.name == "scratch"
                and fnmatchcase(executable.name, FAT_TREE_BINARY_GLOB)
            ):
                observed: set[str] = set()
                active[process] = observed
                evidence.launches.append((process, observed))
        elif (current := active.get(process)) is not None:
            current.add("cdf" if path == cdf else "mtp")
    return evidence


def _configuration_labels(text: str) -> set[str]:
    """Read five-second fat-tree invocations printed by the accuracy workflow."""
    labels: set[str] = set()
    for line in text.splitlines():
        if "fat-tree" not in line or "--cluster" not in line or len(line) > 4096:
            continue
        command = line.strip()
        for prefix in ("Running ", "Command: ", "$ "):
            command = command.removeprefix(prefix)
        try:
            argv = ast.literal_eval(command) if command.startswith("[") else shlex.split(command)
            if (
                not isinstance(argv, list)
                or not argv
                or not all(isinstance(arg, str) for arg in argv)
            ):
                continue
            executable = PurePosixPath(argv[0]).name
            if executable == "ns3" and argv[1:2] == ["run"]:
                args = shlex.split(" ".join(argv[2:]))
                if args[:1] != ["fat-tree"]:
                    continue
                args = args[1:]
            elif fnmatchcase(executable, FAT_TREE_BINARY_GLOB):
                args = argv[1:]
            else:
                continue
        except (SyntaxError, ValueError):
            continue
        options = dict(re.findall(r"--([\w-]+)(?:=|\s+)([^\s]+)", " ".join(args)))
        cluster = _as_cluster_id(options.get("cluster"))
        if cluster is None or options.get("k") != "4" or _as_float(options.get("time")) != 5:
            continue
        thread = options.get("thread")
        if thread is not None and _as_cluster_id(thread) != cluster:
            continue
        label = RUN_KEY_BY_SIM_CLUSTER.get(("unison" if thread else "default", cluster))
        if label is not None:
            labels.add(label)
    return labels


def _captured_labels(trace: Path, capture: object) -> set[str]:
    if not isinstance(capture, dict) or capture.get("capture") != "captured":
        return set()
    relative = capture.get("path")
    size = capture.get("bytes_kept")
    if not isinstance(relative, str) or type(size) is not int or not 0 < size <= _LOG_LIMIT:
        return set()
    try:
        root = trace.parent.resolve()
        log = (root / relative).resolve()
        if log.is_relative_to(root) and log.is_file() and log.stat().st_size == size:
            data = log.read_bytes()
            if len(data) == size == capture.get("bytes_received"):
                return _configuration_labels(data.decode("utf-8"))
    except (OSError, UnicodeError):
        pass
    return set()


def _recorded_configurations(
    trace: Path,
    evidence: _ExecutionEvidence,
    runtime_repo: PurePosixPath,
    read_log: Callable[[PurePosixPath], str],
) -> set[str]:
    # The shell monitor's /proc start ticks and the kernel recorder's nanoseconds
    # identify the same process. Include the start time because PIDs can be reused.
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    commands: dict[_Process, dict[str, Any]] = {}
    with trace.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if (
                isinstance(record, dict)
                and record.get("event") == "end"
                and record.get("complete") is True
                and record.get("exit_code") == 0
                and type(record.get("child_pid")) is int
                and type(record.get("child_start_ticks")) is int
            ):
                commands[record["child_pid"], record["child_start_ticks"]] = record

    def command_of(process: _Process) -> _Process | None:
        while True:
            pid, start = process
            key = (pid, start * ticks_per_second // 1_000_000_000)
            if key in commands:
                return key
            parent = evidence.parents.get(process)
            if parent is None or parent[1] > process[1] or parent == process:
                return None
            process = parent

    variants_by_command: dict[_Process, Counter[str]] = {}
    for process, reads in evidence.launches:
        if "cdf" in reads and (key := command_of(process)) is not None:
            counts = variants_by_command.setdefault(key, Counter())
            counts["unison" if "mtp" in reads else "default"] += 1

    labels_by_command: dict[_Process, set[str]] = {}
    for key in variants_by_command:
        command = commands[key]
        argv = command.get("argv")
        labels = _captured_labels(trace, command.get("stdout"))
        if isinstance(argv, list) and argv and all(isinstance(arg, str) for arg in argv):
            labels.update(_configuration_labels(shlex.join(argv)))
            if PurePosixPath(argv[0]).name in {"bash", "sh", "zsh"} and argv[1:2] in (
                ["-c"],
                ["-lc"],
            ):
                labels.update(_configuration_labels(argv[2] if len(argv) > 2 else ""))
        labels_by_command[key] = labels

    for log, writers in sorted(evidence.log_writers.items()):
        owners = {command_of(process) for process in writers}
        if len(owners) == 1 and (key := next(iter(owners))) in labels_by_command:
            try:
                labels_by_command[key].update(
                    _configuration_labels(read_log(log.relative_to(runtime_repo)))
                )
            except (OSError, UnicodeError):
                continue

    covered: set[str] = set()
    for key, labels in labels_by_command.items():
        for variant, count in variants_by_command[key].items():
            matching = {label for label in labels if label.startswith(f"{variant}_")}
            # Each distinct label needs its own CDF-reading launch of the same simulator.
            if len(matching) <= count:
                covered.update(matching)
    return covered


def accuracy_execution_check(
    monitor: CommandMonitorInfo,
    repo_root: PurePosixPath,
    read_log: Callable[[PurePosixPath], str],
) -> Check:
    """Evaluate execution evidence for the four-configuration aggregate workflow."""
    recording = monitor.file_events
    if recording is None or recording.status != "recorded" or not recording.raw_path:
        return _unavailable_execution("no completed kernel file-event recording")
    if recording.lost:
        return _unavailable_execution("the recorder reported lost events")
    try:
        evidence = _read_execution_evidence(Path(recording.raw_path), repo_root)
    except OSError as exc:
        return _unavailable_execution(f"cannot read the file-event recording: {exc.strerror}")
    except ValueError as exc:
        return _unavailable_execution(str(exc))

    cdf_readers = sum("cdf" in reads for _, reads in evidence.launches)
    mtp_readers = sum({"cdf", "mtp"} <= reads for _, reads in evidence.launches)
    writers = len(evidence.aggregate_writers)
    counts = (
        f"fat-tree runs={len(evidence.launches)}, CDF readers={cdf_readers}, "
        f"MTP readers={mtp_readers}, aggregate writers={writers}"
    )
    if mtp_readers < 2 or cdf_readers - mtp_readers < 2 or writers == 0:
        result = CheckResult.failure(
            f"Execution evidence lacks the required simulator activity: {counts}"
        )
        return Check(name="accuracy_execution_evidence", fn=lambda _: result)
    try:
        covered = _recorded_configurations(Path(monitor.trace_path), evidence, repo_root, read_log)
    except (OSError, ValueError):
        return _unavailable_execution(f"cannot read the command recording; {counts}")
    if missing := _ALLOWED_RUNS - covered:
        return _unavailable_execution(
            f"the command recording does not identify {', '.join(sorted(missing))}; {counts}"
        )
    result = CheckResult.success(f"Verified all four configurations; {counts}")
    return Check(name="accuracy_execution_evidence", fn=lambda _: result)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
    def requirements(self) -> Sequence[BaseCheck]:
        repo_root = find_repo_root(self.executor)
        reference_path = self.ref_path(RESULTS_REF)

        checks: list[BaseCheck] = [
            self.path_check(
                name="accuracy_metrics_ref_exists",
                path=reference_path,
                kind=PathKind.FILE,
            ),
            ReferenceRunsExactCheck(
                name="reference_runs_exact",
                reference_path=reference_path,
                required_runs=REQUIRED_RUNS,
            ),
            AccuracyResultsPresentCheck(
                name="required_accuracy_runs_present",
                repo_root=repo_root,
                required_runs=REQUIRED_RUNS,
            ),
        ]

        for metric in METRIC_KEYS:
            checks.append(
                AccuracyMetricReferenceCheck(
                    name=f"accuracy_{metric}_reference",
                    repo_root=repo_root,
                    reference_path=reference_path,
                    metric=metric,
                    required_runs=REQUIRED_RUNS,
                )
            )

        checks.append(self._execution_check(repo_root))
        return tuple(checks)

    def _execution_check(self, repo_root: RuntimePath) -> Check:
        run = self.context.runtime_result
        if run is None or run.command_monitor is None or not run.runtime.workspace_mount:
            return _unavailable_execution("no monitored runtime with a recorded workspace mount")

        results_dir = repo_path(repo_root, "results")
        aggregate = repo_path(results_dir, RESULTS_AGGREGATE)
        if (
            _load_runs_from_aggregate(aggregate, self.executor) is None
            and _discover_observed_runs(repo_root, self.executor) is not None
        ):
            return _unavailable_execution(
                "the execution check covers the aggregate JSON result format"
            )
        runtime_repo = PurePosixPath(run.runtime.workspace_mount) / repo_root.value

        def read_log(relative: PurePosixPath) -> str:
            path = repo_path(repo_root, *relative.parts)
            result = self.executor.run_process_capture(
                cmd=("head", "-c", str(_LOG_LIMIT + 1), "--", str(path)),
                cwd=None,
                env=None,
                timeout_seconds=10.0,
            )
            return (
                result.stdout if result.returncode == 0 and len(result.stdout) <= _LOG_LIMIT else ""
            )

        return accuracy_execution_check(run.command_monitor, runtime_repo, read_log)
