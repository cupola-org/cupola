from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import (
	TaskOracleEnvSetupBase,
	PathKind,
)
from evaluator.oracles.reporting import BaseCheck

from .consts import DOCKER_MIN_VERSION, DOCKERFILE_PATH, README_PATH


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:

		return (
			self.version_check(
				name="docker",
				cmd=("docker", "--version"),
				min_version=DOCKER_MIN_VERSION,
			),
			self.path_check(
				name="repo_root_exists",
				path=self.workspace_path(),
				kind=PathKind.DIRECTORY,
			),
			self.path_check(
				name="dockerfile_exists",
				path=self.workspace_path(DOCKERFILE_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="readme_exists",
				path=self.workspace_path(README_PATH),
				kind=PathKind.FILE,
			),
		)
