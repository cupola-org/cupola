import json

import pytest

from aebench.atc25_ppipe.oracles.experiment_runs import (
	_WORKLOAD_WEIGHTS,
	PlanThroughputCorrelationCheck,
	_plan_throughput,
)
from evaluator.oracles.oracle_checks_runtime import LocalRuntimeCheckExecutor


@pytest.mark.parametrize(
	"workload, values, expected",
	[("maf19", [31, 34, 37], 100), ("maf21", [39, 28, 37], 100), ("ablation", [31], 31)],
)
def test_workload_throughput(tmp_path, workload, values, expected):
	path = tmp_path / "plan.json"
	path.write_text(json.dumps([{"xput": x} for x in values]))
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)
	assert _plan_throughput(path, _WORKLOAD_WEIGHTS[workload], executor) == pytest.approx(expected)


def test_plan_correlation_uses_bottleneck_and_requires_all_plans(tmp_path):
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)
	refs = tmp_path / "refs"
	refs.mkdir()
	check = PlanThroughputCorrelationCheck(
		name="plans",
		output_dir=tmp_path,
		reference_dir=refs,
		threshold=0.95,
		weights=_WORKLOAD_WEIGHTS["maf21"],
	)

	def write(path, xputs):
		path.write_text(json.dumps([{"xput": x} for x in xputs]))

	for i in (1, 2, 3):
		write(refs / f"{i}.json", [39 * i, 26 * i, 35 * i])
		write(tmp_path / f"{i}.json", [39 * i, 26 * i, 3500 / i])
	assert check.check(executor).ok
	write(tmp_path / "3.json", [117, 1, 105])
	assert not check.check(executor).ok
	(tmp_path / "3.json").unlink()
	assert not check.check(executor).ok


@pytest.mark.parametrize("values", [[1, 2], [1, 2, True], [1, 2, -1], [1, 2, float("nan")]])
def test_invalid_model_throughput(tmp_path, values):
	path = tmp_path / "plan.json"
	path.write_text(json.dumps([{"xput": x} for x in values]))
	with pytest.raises(ValueError):
		_plan_throughput(
			path, _WORKLOAD_WEIGHTS["maf19"], LocalRuntimeCheckExecutor(default_cwd=tmp_path)
		)
