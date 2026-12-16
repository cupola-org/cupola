"""Exercise Unison's build and experiment checks through the phase runner."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from evaluator.loader import load_task_spec
from evaluator.oracles.discovery import discover_oracle_classes
from evaluator.oracles.oracle_checks_runtime import build_oracle_runtime_registry
from evaluator.oracles.reporting import CheckOutcome
from models import OracleInput

TASK_DIR = Path(__file__).resolve().parents[2] / "aebench" / "eurosys24_unison"


@pytest.fixture
def oracle_context(tmp_path: Path) -> Iterator[OracleInput]:
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	spec = load_task_spec(TASK_DIR)
	assert spec.oracle is not None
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
		yield context
	finally:
		registry.close()


@pytest.mark.parametrize(
	("mode", "binary_present", "expected_failure"),
	[
		("verify", True, None),
		("verify", False, "fat-tree optimized binary not built"),
		("invalid", True, "expected 'verify' or 'command'"),
	],
)
def test_unison_build_checks(
	oracle_context: OracleInput,
	monkeypatch: pytest.MonkeyPatch,
	mode: str,
	binary_present: bool,
	expected_failure: str | None,
) -> None:
	monkeypatch.setenv("AE_UNISON_BUILD_MODE", mode)
	workspace = oracle_context.workspace_dir
	for relative_path in (
		"ns3",
		"src/mtp/CMakeLists.txt",
		"build/lib/libns3-mtp-optimized.so",
	):
		path = workspace / relative_path
		path.parent.mkdir(parents=True, exist_ok=True)
		path.touch()
	(workspace / "build/scratch").mkdir()
	if binary_present:
		(workspace / "build/scratch/ns3-fat-tree-optimized").touch()

	phase = next(p for p in discover_oracle_classes(TASK_DIR) if p.name == "artifact_build")
	report = phase.cls(context=oracle_context, logger=logging.getLogger(__name__)).report()

	failures = [entry.message for entry in report.results if entry.outcome == CheckOutcome.FAILED]
	if expected_failure is None:
		assert report.ok, failures
	else:
		assert not report.ok
		assert len(failures) == 1
		assert expected_failure in failures[0]


@pytest.mark.parametrize(
	"outputs",
	[
		"complete",
		"missing",
		"partial",
		"invalid_metrics",
		"doubled",
		"swapped",
		"non_finite",
		"rounded",
	],
)
def test_unison_experiment_checks(oracle_context: OracleInput, outputs: str) -> None:
	reference = TASK_DIR / "refs" / "accuracy_metrics.ref.json"
	runs = json.loads(reference.read_text(encoding="utf-8"))["runs"]
	results = oracle_context.workspace_dir / "results"
	results.mkdir()
	if outputs == "partial":
		runs.pop("unison_c2")
	elif outputs == "invalid_metrics":
		runs = {name: dict.fromkeys(metrics, 0) for name, metrics in runs.items()}
	elif outputs == "doubled":
		runs = {
			name: {metric: value * 2 for metric, value in metrics.items()}
			for name, metrics in runs.items()
		}
	elif outputs == "swapped":
		runs["default_c2"], runs["unison_c2"] = runs["unison_c2"], runs["default_c2"]
	elif outputs == "non_finite":
		runs["default_c4"]["fct"] = "inf"
	elif outputs == "rounded":
		runs["default_c4"]["ffct"] += 0.01
	if outputs != "missing":
		(results / "accuracy_aggregate.json").write_text(
			json.dumps({"runs": runs}), encoding="utf-8"
		)

	phase = next(p for p in discover_oracle_classes(TASK_DIR) if p.name == "experiment_runs")
	report = phase.cls(context=oracle_context, logger=logging.getLogger(__name__)).report()
	entries = {entry.name: entry for entry in report.results}

	assert all("unexpected error" not in entry.message for entry in entries.values()), report
	if outputs in {"complete", "rounded"}:
		assert report.ok, report
	else:
		assert not report.ok
		if outputs in {"missing", "partial", "non_finite"}:
			assert "missing accuracy results" in entries["required_accuracy_runs_present"].message
		else:
			assert entries["required_accuracy_runs_present"].outcome == CheckOutcome.PASSED
			flow_count = entries["accuracy_flow_count_matches_reference"]
			assert flow_count.outcome == CheckOutcome.FAILED
			assert "default_c2: expected" in flow_count.message
