from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck

from .consts import RUN_PY_PATH, resolve_python_shell


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Check that GAIA's own code is runnable.

	GAIA has no compiled artifact and no built image. Here build means the entrypoint loads all its
	sibling modules, carbon, task, scheduling and cluster, and its command line parser builds.
	Running python3 src/run.py -h does exactly that. Third-party dependencies belong to the
	environment and are checked in env_setup.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		return (
			self.command_check(
				name="entrypoint_imports",
				cmd=resolve_python_shell() + f'"$PY" {RUN_PY_PATH} -h',
				cwd=self.runtime_path(),
				timeout_seconds=120.0,
				use_shell=True,
			),
		)
