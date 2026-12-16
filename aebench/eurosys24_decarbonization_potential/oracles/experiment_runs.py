from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	CAPACITY_LATENCY_CAPACITIES,
	CAPACITY_LATENCY_FILE,
	CAPACITY_LATENCY_ROWS,
	CLAIM_TOL,
	DEFAULT_REL_TOL,
	ONE_AND_INF_FILE,
	ONE_AND_INF_INF_ROW,
	ONE_AND_INF_ONE_ROW,
	ONE_AND_INF_REGIONS,
	SCOPED_OUTPUTS,
)
from .parsing import (
	CapacityMonotonicCheck,
	CsvNumericMatchCheck,
	OneVsInfSavingsCheck,
)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Validate the data_output CSVs of the scoped experiments against the committed references.

	It also checks two paper claims that do not depend on the hardware.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns one CsvNumericMatchCheck per entry in SCOPED_OUTPUTS, then the two claim checks.

		The first claim check is the Figures 5 and 6 claim on one_and_inf/savings_mean.csv. The
		second is the idle capacity claim on capacity_latency/emissions.csv. consts.py describes
		both.
		"""
		checks: list[BaseCheck] = []

		# Parts A and B. Each experiment's numbers must reproduce the committed reference CSVs.
		for exp_dir, filename, ref_key in SCOPED_OUTPUTS:
			label = f"{ref_key}/{filename}"
			checks.append(
				CsvNumericMatchCheck(
					name=f"csv_{ref_key}_{filename.removesuffix('.csv')}",
					label=label,
					observed_path=self.runtime_path(exp_dir, "data_output", filename),
					reference_path=self.ref_path(ref_key, filename),
					rel_tol=DEFAULT_REL_TOL,
				)
			)

		# Part C. Paper claim, unlimited migration saves at least as much as a single migration in
		# each region.
		checks.append(
			OneVsInfSavingsCheck(
				name="spatial_inf_ge_one_savings",
				observed_path=self.runtime_path(ONE_AND_INF_FILE),
				one_row=ONE_AND_INF_ONE_ROW,
				inf_row=ONE_AND_INF_INF_ROW,
				expected_regions=ONE_AND_INF_REGIONS,
				tol=CLAIM_TOL,
			)
		)

		# Part D. Paper claim, more idle capacity never raises emissions within a latency budget.
		checks.append(
			CapacityMonotonicCheck(
				name="spatial_capacity_reduces_emissions",
				observed_path=self.runtime_path(CAPACITY_LATENCY_FILE),
				expected_capacities=CAPACITY_LATENCY_CAPACITIES,
				expected_rows=CAPACITY_LATENCY_ROWS,
				tol=CLAIM_TOL,
			)
		)

		return tuple(checks)
