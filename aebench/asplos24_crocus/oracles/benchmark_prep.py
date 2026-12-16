from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .consts import CASE_STUDY_ISLE_FILES, EXPERIMENT_SCRIPTS


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Verify that the experiment inputs, the case-study ISLE files and the scripts, are present."""

	def requirements(self) -> Sequence[BaseCheck]:
		checks: list[BaseCheck] = []

		for rel in CASE_STUDY_ISLE_FILES:
			checks.append(
				self.path_check(
					name=f"isle_{rel}",
					path=self.runtime_path(rel),
					kind=PathKind.FILE,
				)
			)

		for rel in EXPERIMENT_SCRIPTS:
			checks.append(
				self.path_check(
					name=f"script_{rel}",
					path=self.runtime_path(rel),
					kind=PathKind.FILE,
				)
			)

		return tuple(checks)
