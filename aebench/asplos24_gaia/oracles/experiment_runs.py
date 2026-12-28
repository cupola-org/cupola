from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	DEFAULT_REL_TOL,
	FIG11_RESERVED_BASELINE,
	FIG11_RESERVED_STEPS,
	FIG89_BASELINE,
	FIG89_CARBON_AWARE,
	RESULTS_REF,
	RESULTS_SUBDIR,
)
from .parsing import CarbonReductionCheck, GaiaSummaryCheck, ReservedCostReductionCheck


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Validate the agent's results/simulation/pai_1k/*.csv against the committed ground truth and the
	paper's carbon and cost trends.
	"""

	def _summary_path(self, filename: str):
		return self.runtime_path(RESULTS_SUBDIR, filename)

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks for the results directory, each run's summary CSV and the two paper
		claims.

		Each run named in refs/gaia_results.ref.json gets a GaiaSummaryCheck on its carbon_cost and
		dollar_cost, within the ref's rel_tolerance or DEFAULT_REL_TOL. The claim checks cover
		Figures 8 and 9, where carbon-aware policies emit less carbon, and Figure 11, where reserved
		instances lower the dollar cost.
		"""
		ref = json.loads(self.read_text(self.ref_path(RESULTS_REF)))
		runs = ref["runs"]
		rel_tol = float(ref.get("rel_tolerance", DEFAULT_REL_TOL))
		checks: list[BaseCheck] = []

		# The results directory exists.
		checks.append(
			self.path_check(
				name="results_dir_exists",
				path=self.runtime_path(RESULTS_SUBDIR),
				kind=PathKind.DIRECTORY,
			)
		)

		# For each run, the file is present, well formed, and reproduces the reference carbon_cost
		# and dollar_cost within the relative tolerance.
		for filename in sorted(runs):
			expected = runs[filename]
			checks.append(
				GaiaSummaryCheck(
					name=f"summary_{filename.removesuffix('.csv')}",
					path=self._summary_path(filename),
					filename=filename,
					expected_carbon=float(expected["carbon_cost"]),
					expected_dollar=float(expected["dollar_cost"]),
					rel_tol=rel_tol,
				)
			)

		# Paper claim. Carbon-aware shifting emits less carbon than the carbon-agnostic baseline.
		checks.append(
			CarbonReductionCheck(
				name="carbon_aware_reduces_carbon",
				baseline_path=self._summary_path(FIG89_BASELINE),
				baseline_label=FIG89_BASELINE,
				aware_paths=tuple(
					(f, self._summary_path(f)) for f in FIG89_CARBON_AWARE
				),
			)
		)

		# Paper claim. Reserved instances lower the total dollar cost compared with no reserved
		# instances.
		checks.append(
			ReservedCostReductionCheck(
				name="reserved_instances_reduce_cost",
				baseline_label=FIG11_RESERVED_BASELINE,
				baseline_path=self._summary_path(FIG11_RESERVED_BASELINE),
				steps=tuple((f, self._summary_path(f)) for f in FIG11_RESERVED_STEPS),
			)
		)

		return tuple(checks)
