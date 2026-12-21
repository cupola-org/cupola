from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return (
			# The first python3 of at least 3.8, on PATH or in a venv, as tool_lookup describes.
			tool_version_check(
				name="python3_version",
				finder=ToolFinder(
					"python3",
					workspace=self.runtime_path(),
					probe=python_probe((), min_version=(3, 8)),
				),
				args=("--version",),
				min_version=(3, 8, 0),
			),
			self.version_check(
				name="cxx_compiler",
				cmd=("c++", "--version"),
				min_version=(7, 0, 0),
			),
			self.path_check(
				name="artifact_readme",
				path=self.runtime_path("README.rst"),
				kind=PathKind.FILE,
			),
		)
