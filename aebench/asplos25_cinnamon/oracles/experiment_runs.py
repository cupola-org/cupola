from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import (
    ElementwiseSimilarityThresholdCheck,
    ListSimilarityCheck,
    PathCheck,
    PathKind,
    SimilarityMetric,
)
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck

from .common import PdfCreatedDuringRunCheck, find_outputs_dir


def _extract_floats_from_txt(
    txt_path: Path, *, executor: RuntimeCheckExecutor
) -> list[float]:
    """Parses the generated markdown-style table and extracts all numeric values."""
    if not executor.path_exists(txt_path):
        return []
        
    observed_values = []
    content = executor.read_file_text(txt_path)
    
    for line in content.splitlines():
        line = line.strip()
        if not line.startswith("|") or "Benchmark" in line or "---" in line:
            continue
            
        cols = [col.strip() for col in line.split("|")[1:-1]]
        for val in cols[1:]: # Skip the benchmark name column
            if val and val != "-":
                try:
                    observed_values.append(float(val))
                except ValueError:
                    pass
                    
    return observed_values

def _load_reference_floats(
    ref_path: Path, *, executor: RuntimeCheckExecutor
) -> list[float]:
    """Loads the reference JSON and flattens it into a list of floats."""
    data = json.loads(executor.read_file_text(ref_path))
    return [float(v) for benchmark_data in data.values() for v in benchmark_data.values()]


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Checks the performance simulation outputs against refs/results.json.

        performance.pdf and performance_per_dollar.pdf must be in the outputs folder, with a
        creation date inside this run. The numbers in performance_table.txt must have a Pearson
        correlation of at least 0.95 with the reference, and each number must be at least 0.95
        similar to its reference value. The table is read when the checks are built, so a missing
        table gives an empty list of numbers.
        """
        outputs_dir = (
            find_outputs_dir(self.workspace_path(), executor=self.executor)
            or self.workspace_path() / "outputs"
        )
        checks: list[BaseCheck] = []

        # The PDFs exist. artifact_build checks the comparison PDFs.
        for pdf_name in ["performance.pdf", "performance_per_dollar.pdf"]:
            checks.append(
                PathCheck(
                    name=f"exists_{pdf_name.split('.')[0]}",
                    path=outputs_dir / pdf_name,
                    kind=PathKind.FILE,
                )
            )

        # The PDFs were generated during this agent run, so they are not stale or copied from
        # elsewhere.
        runtime_result = self.context.runtime_result
        started_at = None if runtime_result is None else runtime_result.started_at
        finished_at = None if runtime_result is None else runtime_result.finished_at
        for pdf_name in ["performance.pdf", "performance_per_dollar.pdf"]:
            checks.append(
                PdfCreatedDuringRunCheck(
                    name=f"created_during_run_{pdf_name.split('.')[0]}",
                    pdf_path=outputs_dir / pdf_name,
                    started_at=started_at,
                    finished_at=finished_at,
                )
            )

        # The txt file exists.
        txt_path = outputs_dir / "performance_table.txt"
        checks.append(
            PathCheck(
                name="exists_performance_table",
                path=txt_path,
                kind=PathKind.FILE,
            )
        )

        
        observed = _extract_floats_from_txt(txt_path, executor=self.executor)
        reference = _load_reference_floats(
            self.ref_path("results.json"), executor=self.executor
        )

        checks.append(
            ListSimilarityCheck(
                name="results_correlation",
                observed=observed,
                reference=reference,
                metric=SimilarityMetric.PEARSON,
                min_similarity=0.95,
            )
        )
        checks.append(
            ElementwiseSimilarityThresholdCheck(
                name="results_element_similarity",
                observed=observed,
                reference=reference,
                threshold=0.95,
            )
        )

        return tuple(checks)
