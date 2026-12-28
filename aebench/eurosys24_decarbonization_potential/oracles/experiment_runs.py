from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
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

	The repository commits the same CSVs as refs/, so each one must also have been written during the
	run. It also checks two paper claims that do not depend on the hardware.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a CsvNumericMatchCheck and a WrittenDuringRunCheck per entry in SCOPED_OUTPUTS,
		then the two claim checks.

		The first claim check is the Figures 5 and 6 claim on one_and_inf/savings_mean.csv. The
		second is the idle capacity claim on capacity_latency/emissions.csv. consts.py describes
		both.
		"""
		checks: list[BaseCheck] = []
		started_at = run_start(self.context)

		# Parts A and B. Each experiment's numbers must reproduce the committed reference CSVs, and
		# the run must have written each CSV, since the committed files already match.
		for exp_dir, filename, ref_key in SCOPED_OUTPUTS:
			label = f"{ref_key}/{filename}"
			stem = filename.removesuffix(".csv")
			observed_path = self.runtime_path(exp_dir, "data_output", filename)
			checks.append(
				CsvNumericMatchCheck(
					name=f"csv_{ref_key}_{stem}",
					label=label,
					observed_path=observed_path,
					reference_path=self.ref_path(ref_key, filename),
					rel_tol=DEFAULT_REL_TOL,
				)
			)
			checks.append(
				WrittenDuringRunCheck(
					name=f"fresh_{ref_key}_{stem}",
					label=label,
					path=observed_path,
					started_at=started_at,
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
