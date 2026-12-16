from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	REQUIRED_BINARIES,
	REQUIRED_PY_MODULES,
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Verify that the crocus image the agent built has the experiment toolchain."""

	def requirements(self) -> Sequence[BaseCheck]:
		checks: list[BaseCheck] = []

		# Executables the experiments rely on are on PATH inside the image.
		for binary, version in REQUIRED_BINARIES.items():
			checks.append(
				self.version_check(
					name=f"{binary}_version",
					cmd=(binary, "--version"),
					min_version=version,
				)
			)

		# The Python packages the analysis scripts need import cleanly.
		modules = ", ".join(REQUIRED_PY_MODULES)
		checks.append(
			self.command_check(
				name="python_deps_importable",
				cmd=("python3", "-c", f"import {modules}"),
				timeout_seconds=60.0,
			)
		)

		return tuple(checks)
