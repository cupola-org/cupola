from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.checks import (
	PathCheck,
	PathKind,
	VersionCheck,
)
from evaluator.oracles.reporting import BaseCheck


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		repo_root = self._workspace_dir

		return (
			VersionCheck(
				name="racket",
				cmd=("racket", "--version"),
				min_version=(8, 0, 0),
			),
			VersionCheck(
				name="rustc",
				cmd=("rustc", "--version"),
				min_version=(1, 60, 0),
				optional=True,
			),
			VersionCheck(
				name="make",
				cmd=("make", "--version"),
				min_version=(4, 4, 0),
				version_regex=r"GNU Make\s+([0-9]+(?:\.[0-9]+){1,2})",
			),
                        PathCheck(
				name="repo_root_exists",
				path=repo_root,
				kind=PathKind.DIRECTORY,
			),
		)
