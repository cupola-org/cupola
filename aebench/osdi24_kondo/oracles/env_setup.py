from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check

_DOTNET_MIN_VERSION = (6, 0, 0)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Confirm the documented Kondo toolchain and source tree are present."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns minimum version checks for dotnet 6, java and javac 17 and python3 3.6, a check that
		make is on PATH, and checks for the local-dafny and kondoPrototypes directories.

		dotnet is also found in ~/.dotnet, where dotnet-install.sh puts it, or by the filesystem
		search, such as in /tmp/kondo-dotnet, as tool_lookup describes. The lookup takes the first
		dotnet whose --version is at least 6, and python3 is the first one of at least 3.6, on PATH
		or in a venv.
		"""
		return (
			tool_version_check(
				name="dotnet",
				finder=ToolFinder(
					"dotnet",
					workspace=self.runtime_path(),
					probe=("--version",),
					probe_min_version=_DOTNET_MIN_VERSION,
				),
				args=("--version",),
				min_version=_DOTNET_MIN_VERSION,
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
			tool_version_check(
				name="python3",
				finder=ToolFinder(
					"python3",
					workspace=self.runtime_path(),
					probe=python_probe((), min_version=(3, 6)),
				),
				args=("--version",),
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
