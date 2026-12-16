from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase, PathKind

from .consts import BASELINE_BINARY_PATH, GOLF_BINARY_PATH, TESTER_BINARY_PATH


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence:
		return (
			self.path_check(
				name="golf_binary",
				path=self.runtime_path(GOLF_BINARY_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="baseline_binary",
				path=self.runtime_path(BASELINE_BINARY_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="tester_binary",
				path=self.runtime_path(TESTER_BINARY_PATH),
				kind=PathKind.FILE,
			),
		)
