from __future__ import annotations
import base64
import json
import tempfile
from dataclasses import dataclass
import pstats
from collections.abc import Sequence
from pathlib import Path

from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import ListSimilarityCheck
from evaluator.oracles.oracle_checks_runtime import (
    RuntimeCheckExecutor,
    RuntimePath,
    check_read_file_text,
)

# Large enough for the base64 text of a cProfile dump. The reference profile is about 110 KB.
_PERF_CAPTURE_LIMIT_CHARS = 64 * 1024 * 1024


def _runtime_paths(paths: Sequence[Path]) -> list[RuntimePath]:
    """Converts paths from executor.glob into runtime paths."""
    return [RuntimePath.from_parts(path.as_posix()) for path in paths]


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

@dataclass(frozen=True, slots=True, kw_only=True)
class JSONPlotAggregateStructCheck(BaseCheck):
    name: str
    out_dir: RuntimePath
    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        from .const import EXPECTED_FILES, EXPECTED_STRUCTURES
        expected_files = set(EXPECTED_FILES)
        expected_structs = set(EXPECTED_STRUCTURES)

        found_structs = set()
        found_files = set()
        
        if not executor.path_exists(self.out_dir):
            return CheckResult.failure(f"Directory not found: {self.out_dir}")
            
        entries = _runtime_paths(executor.glob(self.out_dir, "*"))
        subdirs = [d for d in entries if executor.path_is_dir(d)]
        if not subdirs:
            return CheckResult.failure(f"No run directories found in {self.out_dir}")
            
        try:
            latest_dir = _newest_path(subdirs, executor)
        except OSError as e:
            return CheckResult.failure(f"Cannot find the latest run directory: {e}")
        
        for json_file in _runtime_paths(executor.glob(latest_dir, "**/*.json")):
            found_files.add(json_file.value.name)
            try:
                data = json.loads(check_read_file_text(json_file, executor=executor))
                boxes = data.get("pool", {}).get("boxes", {})
                for box in boxes.values():
                    if "type" in box:
                        found_structs.add(box["type"])
            except Exception:
                pass
                
        missing_files = expected_files - found_files
        if missing_files:
            return CheckResult.failure(f"Missing expected plot files: {missing_files}")
            
        missing_structs = expected_structs - found_structs
        if missing_structs:
            return CheckResult.failure(f"Missing required kernel structures across plots: {missing_structs}")
            
        return CheckResult.success(message=f"Found all {len(expected_files)} files and {len(expected_structs)} structures.")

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
            ),
            # 2. Verify that the performance profile is statistically similar to the reference
            # baseline, for claim C4.
            PStatsSimilarityCheck(
                name="perf_similarity_matches_baseline",
                observed_perf_file=self.runtime_path("tmp", "visualinux-sync.perf"),
                reference_perf_file=self.ref_path("performance.ref.perf")
            ),
        )