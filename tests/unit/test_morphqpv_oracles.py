"""Exercise MorphQPV's CSV coverage checks through the experiment phase."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest

from evaluator.loader import load_task_spec
from evaluator.oracles.discovery import discover_oracle_classes
from evaluator.oracles.oracle_checks_runtime import build_oracle_runtime_registry
from evaluator.oracles.reporting import CheckOutcome
from models import OracleInput

TASK_DIR = Path(__file__).resolve().parents[2] / "aebench" / "asplos24_morphqpv"


@pytest.mark.parametrize(
	("truncated_csv", "reference_rows"),
	[
		(None, 0),
		("fig12-confidence/distribution_samples64.csv", 128),
		("table4-compare/overhead.csv", 16),
		("fig15a-ablation_study/accuracy.csv", 10),
	],
)
def test_experiment_phase_requires_all_reference_rows(
	tmp_path: Path, truncated_csv: str | None, reference_rows: int
) -> None:
	workspace = tmp_path / "workspace"
	examples = workspace / "examples"
	shutil.copytree(TASK_DIR / "refs", examples)
	for relative_path in (
		"fig11a-theorem1/fig9(a).svg",
		"fig11b-theorem2/fig9(b)-theorem2.svg",
		"fig11-opt_strategy/optimize.pdf",
		"fig12(b)-solvers_compare/runtime.svg",
	):
		plot = examples / relative_path
		plot.parent.mkdir(parents=True, exist_ok=True)
		plot.write_text("Synthetic fixture for the plot presence check.", encoding="utf-8")

	if truncated_csv is not None:
		csv_path = examples / truncated_csv
		rows = csv_path.read_text(encoding="utf-8").splitlines(keepends=True)
		assert len(rows) == reference_rows + 1
		csv_path.write_text("".join(rows[:-1]), encoding="utf-8")

	spec = load_task_spec(TASK_DIR)
	context = OracleInput(
		task_dir=TASK_DIR,
		artifact_dir=TASK_DIR / "artifact",
		workspace_dir=workspace,
		output_dir=tmp_path / "output",
		oracle_targets=spec.oracle.targets,
		oracle_phase_targets=spec.oracle.phase_targets,
	)
	registry = build_oracle_runtime_registry(context)
	context.runtime_registry = registry
	try:
		phase = next(p for p in discover_oracle_classes(TASK_DIR) if p.name == "experiment_runs")
		report = phase.cls(context=context, logger=logging.getLogger(__name__)).report()
	finally:
		registry.close()

	if truncated_csv is None:
		assert report.ok
	else:
		failures = [
			entry.message for entry in report.results if entry.outcome == CheckOutcome.FAILED
		]
		assert not report.ok
		assert failures and all(
			f"missing 1 of {reference_rows} reference rows" in message for message in failures
		)
