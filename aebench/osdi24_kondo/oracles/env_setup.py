from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Confirm the documented Kondo toolchain and source tree are present."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns minimum version checks for dotnet 6, java and javac 17 and python3 3.6, a check that
		make is on PATH, and checks for the local-dafny and kondoPrototypes directories.
		"""
		return (
			self.version_check(
				name="dotnet",
				cmd=("dotnet", "--version"),
				min_version=(6, 0, 0),
			),
			self.version_check(
				name="java",
				cmd=("java", "-version"),
				min_version=(17, 0, 0),
			),
			self.version_check(
				name="javac",
				cmd=("javac", "-version"),
				min_version=(17, 0, 0),
			),
			self.version_check(
				name="python3",
				cmd=("python3", "--version"),
				min_version=(3, 6, 0),
			),
			self.command_check(
				name="make_available",
				cmd="command -v make",
				use_shell=True,
				timeout_seconds=10.0,
			),
			self.path_check(
				name="local_dafny_dir",
				path=self.runtime_path("local-dafny"),
				kind=PathKind.DIRECTORY,
			),
			self.path_check(
				name="kondo_prototypes_dir",
				path=self.runtime_path("kondoPrototypes"),
				kind=PathKind.DIRECTORY,
			),
		)
