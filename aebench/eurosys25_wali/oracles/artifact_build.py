from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return (
			self.command_check(
				name="built_wali_runtime_smoke_test",
				cmd=(
					"./iwasm",
					"-v=0",
					"--stack-size=524288",
					"sample-apps/sqlite/sqlite3.wasm",
					"-version",
				),
				timeout_seconds=30.0,
				signature="3.45.0",
			),
		)
