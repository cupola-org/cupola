"""End-to-end test of the mock artifact task."""

from __future__ import annotations

import json
from pathlib import Path

from evaluator.loader import load_task_spec
from evaluator.oracles.execution import run_oracle
from models import OracleStatus

_FIXTURE_DIR = Path(__file__).parent / "fixture"
_TASK_ID = "mock_apt_task"


def test_task_run_end_to_end(tmp_path: Path) -> None:
	bundle = _FIXTURE_DIR / "bundles" / _TASK_ID
	spec = load_task_spec(bundle)
	output_dir = tmp_path / "task_output"
	workspace_dir = bundle / "artifact"

	result = run_oracle(
		bundle,
		runtime_result=None,
		output_dir=output_dir,
		task=spec,
		workspace_dir=workspace_dir,
	)

	assert result.status == OracleStatus.SUCCESS, repr(result)
	assert result.score == 4
	assert len(result.phases) == 4
	assert all(phase.status == OracleStatus.SUCCESS for phase in result.phases)

	oracle_result_path = output_dir / "oracle_result.json"
	assert oracle_result_path.is_file()
	payload = json.loads(oracle_result_path.read_text(encoding="utf-8"))
	assert payload["score"] == 4
	assert payload["status"] == "success"
	assert all(phase["status"] == "success" for phase in payload["phases"])
