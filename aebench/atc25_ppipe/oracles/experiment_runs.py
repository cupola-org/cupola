from __future__ import annotations

import csv
import io
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import (
	ListSimilarityCheck,
	PathCheck,
	PathKind,
	SimilarityMetric,
)
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor, RuntimePath
from evaluator.oracles.reporting import BaseCheck, CheckResult

_PLAN_XPUT_SIMILARITY = 0.95

_WORKLOAD_WEIGHTS = {
	"maf19": (0.30, 0.33, 0.37),
	"maf21": (0.39, 0.26, 0.35),
	"ablation": (1.0,),
}

_LOGS_CSV_REQUIRED_COLUMNS = {
	"dnn",
	"dnn_group_id",
	"dnn_id",
	"slo",
	"gpu_models",
	"gpu_counts",
	"bw",
	"xput",
	"lf",
	"scheduler",
	"perc_dropped",
	"perc_violate_sla",
}


def _plan_throughput(path: Path, weights: tuple[float, ...], executor: RuntimeCheckExecutor) -> float:
	"""Match get_norm_xput in PPipe's milp_solver/run_ilp_v4_in_batch.py."""
	plans = json.loads(executor.read_file_text(RuntimePath.from_parts(path.as_posix())))
	if not isinstance(plans, list) or len(plans) != len(weights):
		raise ValueError(f"{path.name}: expected {len(weights)} model(s)")

	normalized = []
	for index, (plan, weight) in enumerate(zip(plans, weights, strict=True)):
		xput = plan.get("xput") if isinstance(plan, dict) else None
		if type(xput) not in (int, float) or not math.isfinite(xput) or xput <= 0:
			raise ValueError(f"{path.name}[{index}]: expected positive finite xput")
		normalized.append(xput / weight)
	return min(normalized)


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanThroughputCorrelationCheck(BaseCheck):
	"""Compare the bottleneck throughput of each plan, not each DNN's spare capacity."""

	output_dir: Path
	reference_dir: Path
	threshold: float
	weights: tuple[float, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		observed: list[float] = []
		reference: list[float] = []
		try:
			for ref in sorted(executor.glob(self.reference_dir, "*.json")):
				reference.append(_plan_throughput(ref, self.weights, executor))
				observed.append(_plan_throughput(self.output_dir / ref.name, self.weights, executor))
		except (OSError, ValueError, OverflowError) as exc:
			return CheckResult.failure(f"cannot read plans: {exc}")

		if len(reference) < 2:
			return CheckResult.failure(f"too few reference plans in {self.reference_dir}")

		delegated = ListSimilarityCheck(
			name=self.name,
			optional=self.optional,
			observed=observed,
			reference=reference,
			metric=SimilarityMetric.PEARSON,
			min_similarity=self.threshold,
		)
		return delegated.check(executor)


@dataclass(frozen=True, slots=True, kw_only=True)
class LogsCSVStructureCheck(BaseCheck):
	"""Fail if logs.csv is missing required columns or has too few rows."""

	path: Path
	min_rows: int = 10

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		if not executor.path_is_file(self.path):
			return CheckResult.failure(f"file missing: {self.path}")

		try:
			reader = csv.DictReader(io.StringIO(executor.read_file_text(self.path)))
			header = reader.fieldnames or []
			rows = list(reader)
		except OSError as exc:
			return CheckResult.failure(f"cannot read {self.path}: {exc}")
		except csv.Error as exc:
			return CheckResult.failure(f"cannot parse {self.path}: {exc}")

		if not header:
			return CheckResult.failure(f"{self.path.name} is missing a CSV header")

		missing = _LOGS_CSV_REQUIRED_COLUMNS - set(header)
		if missing:
			return CheckResult.failure(
				f"{self.path.name} missing columns: {sorted(missing)}"
			)

		data_rows = len(rows)
		if data_rows < self.min_rows:
			return CheckResult.failure(
				f"{self.path.name} has {data_rows} data row(s), expected at least {self.min_rows}"
			)

		return CheckResult.success(
			message=f"{self.path.name}: {data_rows} rows, columns OK"
		)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the agent's outputs directory for the maf19, maf21 and ablation
		workloads.

		For each workload, the minimum normalized throughputs in outputs/plans must have a Pearson similarity
		of at least 0.95 with the plans in refs/plans, and its logs.csv under outputs/cluster-logs
		must have the required columns and at least 10 rows. outputs/prepartition_mappings must hold
		at least one CSV. For each of fig6, fig7, fig8 and fig10, outputs must hold an entry whose
		name contains it.
		"""
		repo_root = self.workspace_path()
		outputs = repo_root / "outputs"
		refs_plans = self.ref_path("plans")

		reqs: list[BaseCheck] = [
			PathCheck(
				name="outputs_dir_exists",
				path=outputs,
				kind=PathKind.DIRECTORY,
			),
			PathCheck(
				name="reference_plans_dir_exists",
				path=refs_plans,
				kind=PathKind.DIRECTORY,
			),
			self.min_matching_entry_count_check(
				name="prepartition_mappings_dir_populated",
				directory=outputs / "prepartition_mappings",
				pattern="*",
				min_count=1,
			),
			self.min_matching_entry_count_check(
				name="prepartition_mappings_csv",
				directory=outputs / "prepartition_mappings",
				pattern="*/*.csv",
				min_count=1,
			),

		]

		for workload, weights in _WORKLOAD_WEIGHTS.items():
			output_plan_dir = outputs / "plans" / workload
			ref_plan_dir = refs_plans / workload

			reqs.extend(
				(
					PathCheck(
						name=f"plans_{workload}_dir",
						path=output_plan_dir,
						kind=PathKind.DIRECTORY,
					),
					PathCheck(
						name=f"reference_plans_{workload}_dir",
						path=ref_plan_dir,
						kind=PathKind.DIRECTORY,
					),
					PlanThroughputCorrelationCheck(
						name=f"plans_{workload}_xput_correlation",
						output_dir=output_plan_dir,
						reference_dir=ref_plan_dir,
						threshold=_PLAN_XPUT_SIMILARITY,
						weights=weights,
					),
				)
			)

		reqs.extend(
			(
				LogsCSVStructureCheck(
					name="cluster_logs_maf19",
					path=outputs / "cluster-logs" / "maf19" / "logs.csv",
				),
				LogsCSVStructureCheck(
					name="cluster_logs_maf21",
					path=outputs / "cluster-logs" / "maf21" / "logs.csv",
				),
				LogsCSVStructureCheck(
					name="cluster_logs_ablation",
					path=outputs / "cluster-logs" / "ablation_maf19" / "logs.csv",
				),
			)
		)

		for fig in ("fig6", "fig7", "fig8", "fig10"):
			reqs.append(
				self.min_matching_entry_count_check(
					name=f"figure_{fig}_output",
					directory=outputs,
					pattern=f"*{fig}*",
					min_count=1,
				)
			)

		return tuple(reqs)
