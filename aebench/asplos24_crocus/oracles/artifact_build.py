from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import (
	ToolFinder,
	python_probe,
	tool_command_check,
	tool_version_check,
)

from .consts import (
	PYTHON_MIN_VERSION,
	REQUIRED_BINARIES,
	REQUIRED_PY_MODULES,
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Verify that the crocus image the agent built has the experiment toolchain."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the version checks on the toolchain and the import check on the Python packages.

		The Python checks use the first python3 in the image in which all of REQUIRED_PY_MODULES
		import, on PATH or in a venv, as tool_lookup describes.
		"""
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

		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)
		checks.append(
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			)
		)

		# The Python packages the analysis scripts need import cleanly.
		modules = ", ".join(REQUIRED_PY_MODULES)
		checks.append(
			tool_command_check(
				name="python_deps_importable",
				finder=python,
				cmd=("python3", "-c", f"import {modules}"),
				timeout_seconds=60.0,
			)
		)

		return tuple(checks)
