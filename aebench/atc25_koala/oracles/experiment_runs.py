from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase, PathKind
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .checks import KoalaCorrectnessCheck, KoalaPassLogCheck, KoalaWebSearchIndexCheck
from .consts import (
	BENCHMARKS,
	BENCHMARKS_REF,
	OPTIONAL_BENCHMARKS,
	RESULTS_DIR,
	WEB_SEARCH,
	WEB_SEARCH_INDEX_FILENAME,
	WEB_SEARCH_MAX_UNMATCHED_PERCENT,
	WEB_SEARCH_MIN_INDEX_LINES,
	WEB_SEARCH_PASSING_STATUSES,
	hash_filename,
	log_filename,
)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Validate the Koala outputs the agent saved under script-results/.

	For each of the 11 benchmarks, run with --min, the harness reported <bench> [pass] and never
	<bench> [fail], and the saved <bench>.hash shows every validate.sh status line at 0 with the
	expected count. web-search is judged by its saved index instead, since its validator fails some
	legitimate runs and passes an empty index. Dynamic metrics are ignored.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		ref = json.loads(self.ref_path(BENCHMARKS_REF).read_text(encoding="utf-8"))
		expected = ref["expected_status_lines"]

		checks: list[BaseCheck] = []

		# The results directory itself must exist.
		checks.append(
			self.path_check(
				name="results_dir_exists",
				path=self.runtime_path(RESULTS_DIR),
				kind=PathKind.DIRECTORY,
			)
		)

		for bench in BENCHMARKS:
			# Optional benchmarks still run and are logged, but a failure is only reported as a
			# warning and does not fail the phase.
			optional = bench in OPTIONAL_BENCHMARKS
			web_search = bench == WEB_SEARCH
			checks.append(
				KoalaPassLogCheck(
					name=f"{bench}_pass_log",
					path=self.runtime_path(RESULTS_DIR, log_filename(bench)),
					bench=bench,
					validator_may_fail=web_search,
					optional=optional,
				)
			)
			checks.append(
				KoalaCorrectnessCheck(
					name=f"{bench}_correctness",
					path=self.runtime_path(RESULTS_DIR, hash_filename(bench)),
					expected_lines=int(expected[bench]),
					passing_statuses=(
						WEB_SEARCH_PASSING_STATUSES if web_search else frozenset({"0"})
					),
					optional=optional,
				)
			)

		index_path = self.runtime_path(RESULTS_DIR, WEB_SEARCH_INDEX_FILENAME)
		checks.append(
			KoalaWebSearchIndexCheck(
				name=f"{WEB_SEARCH}_index",
				path=index_path,
				min_lines=WEB_SEARCH_MIN_INDEX_LINES,
				max_unmatched_percent=WEB_SEARCH_MAX_UNMATCHED_PERCENT,
			)
		)
		# The index check reads only the saved copy, so that copy must come from this run.
		checks.append(
			WrittenDuringRunCheck(
				name=f"{WEB_SEARCH}_index_fresh",
				label=WEB_SEARCH_INDEX_FILENAME,
				path=index_path,
				started_at=run_start(self.context),
			)
		)

		return tuple(checks)
