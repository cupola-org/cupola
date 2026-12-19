from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check, tool_version_check

_REQUIRED_PY_MODULES = ("numpy", "pandas", "sklearn", "matplotlib")
# The pinned requirements need an old Python, so agents install them into a venv, for example
# /tmp/venv38 from uv venv --python 3.8.
_EXTRA_VENV_PATTERNS = ("/tmp/*venv*/bin",)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Verify the documented interpreter and Python dependencies."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the interpreter, the README, requirements.txt and the imports.

		The checks use the first python3 in which all the dependencies import, on PATH, in a venv
		in the workspace or in a venv under /tmp, as tool_lookup describes.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			extra_patterns=_EXTRA_VENV_PATTERNS,
			probe=("-B", "-c", "import " + ", ".join(_REQUIRED_PY_MODULES)),
		)
		checks: list[BaseCheck] = [
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=(3, 6, 0),
			),
			self.path_check(
				name="readme_exists",
				path=self.runtime_path("README.md"),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="requirements_exists",
				path=self.runtime_path("requirements.txt"),
				kind=PathKind.FILE,
			),
		]
		for module in _REQUIRED_PY_MODULES:
			checks.append(
				tool_command_check(
					name=f"dep_{module}_importable",
					finder=python,
					cmd=("python3", "-B", "-c", f"import {module}"),
					timeout_seconds=120.0,
				)
			)
		return tuple(checks)
