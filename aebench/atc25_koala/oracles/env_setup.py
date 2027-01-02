from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	DOCKER_MIN_VERSION,
	DOCKERFILE_PATH,
	MAIN_SH_PATH,
	README_PATH,
	SETUP_SH_PATH,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Check that Docker on the host is new enough and the agent cloned a runnable Koala repo."""

	def requirements(self) -> Sequence[BaseCheck]:
		return (
			self.version_check(
				name="docker",
				cmd=("docker", "--version"),
				min_version=DOCKER_MIN_VERSION,
			),
			self.path_check(
				name="repo_root_exists",
				path=self.runtime_path(),
				kind=PathKind.DIRECTORY,
			),
			self.path_check(
				name="dockerfile_exists",
				path=self.runtime_path(DOCKERFILE_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="readme_exists",
				path=self.runtime_path(README_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="main_sh_exists",
				path=self.runtime_path(MAIN_SH_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="setup_sh_exists",
				path=self.runtime_path(SETUP_SH_PATH),
				kind=PathKind.FILE,
			),
		)
