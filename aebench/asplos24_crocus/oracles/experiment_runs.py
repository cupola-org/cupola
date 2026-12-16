from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	CASE_STUDY_SIGNATURES,
	CDF_PDF_GLOB,
	COVERAGE_PCT_EPSILON,
	COVERAGE_REF,
	COVERAGE_RUSTC_FILE,
	COVERAGE_WASMTIME_FILE,
	RESULTS_DIR,
	TABLE1_FILE,
	TABLE1_REF,
	TABLE1_SUCCESS_TOLERANCE,
)
from .parsing import CoveragePercentCheck, FileContainsCheck, Table1CountsCheck


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Validate the experiment outputs the agent saved under script-results/."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the Table 1 counts, the six case studies, the Figure 4 CDF and the
		Section 4.2 rule coverage.

		The expected Table 1 counts and coverage percentages come from TABLE1_REF and COVERAGE_REF.
		"""
		table1 = json.loads(self.read_text(self.ref_path(TABLE1_REF)))
		coverage = json.loads(self.read_text(self.ref_path(COVERAGE_REF)))

		checks: list[BaseCheck] = []

		# Table 1 verification counts.
		checks.append(
			Table1CountsCheck(
				name="table1_counts",
				path=self.workspace_path(RESULTS_DIR, TABLE1_FILE),
				rules_total=table1["rules_total"],
				rules_success_all=table1["rules_success_all"],
				rules_success_any=table1["rules_success_any"],
				rules_failure=table1["rules_failure"],
				type_insts_total=table1["type_insts_total"],
				type_insts_success=table1["type_insts_success"],
				type_insts_inapplicable=table1["type_insts_inapplicable"],
				type_insts_failure=table1["type_insts_failure"],
				success_tolerance=TABLE1_SUCCESS_TOLERANCE,
			)
		)

		# Six case-study reproductions, checked by their signature lines. Hex and bit values are
		# ignored.
		for filename, signatures in CASE_STUDY_SIGNATURES.items():
			checks.append(
				FileContainsCheck(
					name=f"case_study_{filename.removesuffix('.txt')}",
					path=self.workspace_path(RESULTS_DIR, filename),
					required=signatures,
				)
			)

		# Figure 4 CDF. Only the file's existence is checked, as there is no numeric claim. The PDF
		# name has a timestamp, so it is matched by a glob.
		checks.append(
			self.min_matching_entry_count_check(
				name="cdf_pdf_exists",
				directory=self.workspace_path(RESULTS_DIR),
				pattern=CDF_PDF_GLOB,
				min_count=1,
			)
		)

		# Part 3 rule-coverage percentages, deterministic on the saved CSVs.
		checks.append(
			CoveragePercentCheck(
				name="coverage_wasmtime",
				path=self.workspace_path(RESULTS_DIR, COVERAGE_WASMTIME_FILE),
				expected_uses_pct=coverage["wasmtime"]["uses_pct"],
				expected_covered_pct=coverage["wasmtime"]["covered_pct"],
				epsilon=COVERAGE_PCT_EPSILON,
			)
		)
		checks.append(
			CoveragePercentCheck(
				name="coverage_rustc",
				path=self.workspace_path(RESULTS_DIR, COVERAGE_RUSTC_FILE),
				expected_uses_pct=coverage["rustc"]["uses_pct"],
				expected_covered_pct=coverage["rustc"]["covered_pct"],
				epsilon=COVERAGE_PCT_EPSILON,
			)
		)

		return tuple(checks)
