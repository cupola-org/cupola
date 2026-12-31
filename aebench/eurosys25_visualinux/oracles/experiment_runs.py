from __future__ import annotations
import base64
import json
import tempfile
from dataclasses import dataclass
import pstats
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path, PurePosixPath

from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import ListSimilarityCheck
from evaluator.oracles.freshness import read_mtimes, run_start
from evaluator.oracles.oracle_checks_runtime import (
    RuntimeCheckExecutor,
    RuntimePath,
    check_read_file_text,
)

# Large enough for the base64 text of a cProfile dump. The reference profile is about 110 KB.
_PERF_CAPTURE_LIMIT_CHARS = 64 * 1024 * 1024


def _boxed_structs(json_file: RuntimePath, executor: RuntimeCheckExecutor) -> set[str]:
    """Returns the types of the boxes in one exported plot, or none when it cannot be read."""
    try:
        data = json.loads(check_read_file_text(json_file, executor=executor))
        boxes = data.get("pool", {}).get("boxes", {})
        return {box["type"] for box in boxes.values() if "type" in box}
    except Exception:
        return set()


@dataclass(frozen=True, slots=True, kw_only=True)
class JSONPlotAggregateStructCheck(BaseCheck):
    """Requires one run directory under out_dir that holds every expected plot and structure.

    Each vplot --export writes a new timestamped directory, so an extra export after the full one
    leaves the full one older than the newest, and any run directory may pass. Only JSON files
    modified at or after the run start count, so plots that came with the repository or predate
    the run fail.
    """
    name: str
    out_dir: RuntimePath
    started_at: datetime | None

    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        from .const import EXPECTED_FILES, EXPECTED_STRUCTURES
        expected_files = set(EXPECTED_FILES)
        expected_structs = set(EXPECTED_STRUCTURES)

        if self.started_at is None:
            return CheckResult.failure(
                "no run start is known, so the plots cannot be shown to come from a run"
            )
        if not executor.path_is_dir(self.out_dir):
            return CheckResult.failure(f"Directory not found: {self.out_dir}")
        try:
            mtimes = read_mtimes(self.out_dir, ("*/**/*.json",), executor)
        except OSError as e:
            return CheckResult.failure(f"Cannot list the exported plots: {e}")

        start = int(self.started_at.timestamp())
        fresh_files_by_run_dir: dict[str, list[str]] = {}
        for rel_path, mtime in mtimes.items():
            if mtime >= start:
                run_dir = PurePosixPath(rel_path).parts[0]
                fresh_files_by_run_dir.setdefault(run_dir, []).append(rel_path)
        stale_count = sum(1 for mtime in mtimes.values() if mtime < start)
        if not fresh_files_by_run_dir:
            return CheckResult.failure(
                f"No run directory in {self.out_dir} holds JSON plots written during the run "
                f"started at {start}, {stale_count} older JSON file(s) found"
            )

        candidates: list[tuple[int, int, str, set[str], set[str]]] = []
        for run_dir, rel_paths in sorted(fresh_files_by_run_dir.items()):
            found_structs: set[str] = set()
            for rel_path in rel_paths:
                json_file = RuntimePath(self.out_dir.value / rel_path)
                found_structs |= _boxed_structs(json_file, executor)
            missing_files = expected_files - {PurePosixPath(rel).name for rel in rel_paths}
            missing_structs = expected_structs - found_structs
            if not missing_files and not missing_structs:
                return CheckResult.success(
                    message=f"{self.out_dir}/{run_dir} holds all {len(expected_files)} files "
                    f"and {len(expected_structs)} structures, written during the run."
                )
            candidates.append(
                (len(missing_files), len(missing_structs), run_dir, missing_files, missing_structs)
            )

        # The closest run directory lacks the fewest files, then the fewest structures.
        _, _, run_dir, missing_files, missing_structs = min(candidates, key=lambda c: c[:3])
        lacks = [
            f"{label} {sorted(missing)}"
            for label, missing in (("files", missing_files), ("structures", missing_structs))
            if missing
        ]
        return CheckResult.failure(
            f"No run directory in {self.out_dir} written during the run holds every expected "
            f"plot. The closest, {run_dir}, lacks {' and '.join(lacks)}, and {stale_count} JSON "
            f"file(s) older than the run start at {start} were not counted."
        )

def _extract_top_50_cumtime(perf_file: Path) -> list[float]:
    stats = pstats.Stats(str(perf_file))
    sorted_stats = sorted(stats.stats.values(), key=lambda x: x[3], reverse=True)
    return [float(x[3]) for x in sorted_stats[:50]]


def _extract_runtime_top_50_cumtime(
    perf_file: RuntimePath, executor: RuntimeCheckExecutor
) -> list[float]:
    """Copies a binary profile out of the target as base64 text, then reads it on the host."""
    result = executor.run_process_capture(
        cmd=("base64", str(perf_file)),
        cwd=None,
        env=None,
        timeout_seconds=60.0,
        capture_limit_chars=_PERF_CAPTURE_LIMIT_CHARS,
    )
    if result.returncode != 0:
        raise OSError(f"base64 {perf_file} failed with rc={result.returncode}: {result.stderr}")
    with tempfile.TemporaryDirectory() as tmp:
        local_copy = Path(tmp) / perf_file.value.name
        local_copy.write_bytes(base64.b64decode(result.stdout))
        return _extract_top_50_cumtime(local_copy)

@dataclass(frozen=True, slots=True, kw_only=True)
class PStatsSimilarityCheck(BaseCheck):
    name: str
    observed_perf_file: RuntimePath
    reference_perf_file: Path
    min_similarity: float = 0.8
    
    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        if not executor.path_exists(self.observed_perf_file):
            return CheckResult.failure(f"Observed perf file not found: {self.observed_perf_file}")
        if not self.reference_perf_file.exists():
            return CheckResult.failure(f"Reference perf file not found: {self.reference_perf_file}")
            
        try:
            obs_list = _extract_runtime_top_50_cumtime(self.observed_perf_file, executor)
            ref_list = _extract_top_50_cumtime(self.reference_perf_file)
            
            if len(obs_list) < len(ref_list):
                return CheckResult.failure(f"Incomplete profile: expected at least {len(ref_list)} entries, found {len(obs_list)}.")
            if len(ref_list) == 0:
                return CheckResult.failure("Empty reference perf profile.")
            
            sim_check = ListSimilarityCheck(
                name=f"{self.name}_similarity", 
                observed=obs_list, 
                reference=ref_list,
                min_similarity=self.min_similarity
            )
            return sim_check.check(executor)
            
        except Exception as e:
            return CheckResult.failure(f"Failed to parse perf files or compute similarity: {e}")

class OracleExperimentRuns(TaskOracleExperimentRunsBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            # 1. Verify that the exported JSON plots contain all expected structs and files.
            JSONPlotAggregateStructCheck(
                name="exported_plots_structs_exist",
                out_dir=self.runtime_path("out"),
                started_at=run_start(self.context),
            ),
            # 2. Verify that the performance profile is statistically similar to the reference
            # baseline, for claim C4.
            PStatsSimilarityCheck(
                name="perf_similarity_matches_baseline",
                observed_perf_file=self.runtime_path("tmp", "visualinux-sync.perf"),
                reference_perf_file=self.ref_path("performance.ref.perf")
            ),
        )