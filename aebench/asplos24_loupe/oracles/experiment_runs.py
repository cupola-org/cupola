from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.reporting import BaseCheck

from .common import LoupeRunEvidenceCheck, LoupeTablesCheck


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		reference = self.ref_path("nginx_wrk.ref.json")
		return (
			LoupeTablesCheck(
				name="complete_semantic_syscall_tables",
				workspace=self.workspace_path(),
				reference=reference,
			),
			LoupeRunEvidenceCheck(
				name="complete_execution_evidence",
				workspace=self.workspace_path(),
				reference=reference,
			),
		)
