from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import (
    ElementwiseSimilarityThresholdCheck,
    ListSimilarityCheck,
    PathKind,
    SimilarityMetric,
)
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, run_start
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult

_NAME_SAFE_TRANSLATION = str.maketrans({"/": "_", ".": "_", "-": "_", "(": "", ")": ""})

# Minimum Pearson correlation for the sampled quantities. Repeat trials of the same configuration
# differ, so they are compared by their trend.
_SAMPLED_CORRELATION = 0.70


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

        expected_outputs = (*visual_artifacts, *identity_columns)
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

        return tuple(reqs)
