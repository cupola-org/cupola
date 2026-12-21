from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck

from .common import TARGETS


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Check the evaluation scripts, target descriptions and benchmark suites."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a path check for each script and target description and the suite sizes."""
		paths = (
			"ASPLOS25.md",
			"infra/platforms-eval.sh",
			"infra/platforms/cross-plot.py",
			*(f"src/platforms/{source}.rkt" for source in TARGETS.values()),
		)
		return (
			*(
				self.path_check(name=path, path=self.runtime_path(path), kind=PathKind.FILE)
				for path in paths
			),
			*(
				self.min_matching_entry_count_check(
					name=f"{suite}_benchmarks",
					directory=self.runtime_path("bench", suite),
					pattern="*.fpcore",
					min_count=count,
				)
				for suite, count in (("hamming", 6), ("mathematics", 11))
			),
		)
