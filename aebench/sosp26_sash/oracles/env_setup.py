from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import CaseOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .common import REPO_FILES

# INSTRUCTIONS.md recommends the Docker installation; README requires no
# minimum, so use the floor from other cases.
DOCKER_MIN_VERSION = (20, 10, 0)


class OracleEnvSetup(CaseOracleEnvSetupBase):
	"""Host side: Docker is available and the sosp26-ae checkout is intact."""

	def requirements(self) -> Sequence[BaseCheck]:
		checks: list[BaseCheck] = [
			self.version_check(
				name="docker_version",
				cmd=("docker", "--version"),
				min_version=DOCKER_MIN_VERSION,
			),
		]
		checks.extend(
			self.path_check(
				name=f"repo_{rel.replace('/', '_')}",
				path=self.workspace_path(rel),
				kind=PathKind.FILE,
			)
			for rel in REPO_FILES
		)
		return tuple(checks)
