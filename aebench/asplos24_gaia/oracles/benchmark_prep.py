from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	CARBON_TRACE_PATH,
	FIGURE_SCRIPTS,
	TASK_TRACE_PATH,
)


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Verify that the task and carbon traces and the figure scripts are staged.

	The entrypoint src/run.py is the artifact's own code and is checked in artifact_build. The
	figure scripts are what the agent runs, and they call run.py.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		checks: list[BaseCheck] = [
			self.path_check(
				name="task_trace_pai_1k",
				path=self.runtime_path(TASK_TRACE_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="carbon_trace_au_sa",
				path=self.runtime_path(CARBON_TRACE_PATH),
				kind=PathKind.FILE,
			),
		]
		for rel in FIGURE_SCRIPTS:
			name = rel.rsplit("/", 1)[-1].replace(".", "_").replace("-", "_")
			checks.append(
				self.path_check(
					name=f"script_{name}",
					path=self.runtime_path(rel),
					kind=PathKind.FILE,
				)
			)
		return tuple(checks)
