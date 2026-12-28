from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .consts import WORKLOAD_CONFIGS
from .parsing import EinsumEvaluationCheck

_EVALUATION_LOG_DIR = "evaluation/logs"


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the evaluation check on the workload logs and a freshness check per log."""
		started_at = run_start(self.context)
		logs = {
			workload: self.runtime_path(_EVALUATION_LOG_DIR, f"{workload}.log")
			for workload, _ in WORKLOAD_CONFIGS
		}
		checks: list[BaseCheck] = [
			EinsumEvaluationCheck(
				name="einsum_tree_evaluation",
				logs=logs,
				evaluation_dir=self.runtime_path("evaluation"),
				reference_path=self.ref_path("workloads.ref.json"),
			)
		]
		checks.extend(
			WrittenDuringRunCheck(
				name=f"{workload}_log_written_during_run",
				label=f"{_EVALUATION_LOG_DIR}/{workload}.log",
				path=path,
				started_at=started_at,
			)
			for workload, path in logs.items()
		)
		return tuple(checks)
