from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check

from .consts import DAFNY_DIR

_PYTHON_MIN_VERSION = (3, 6, 0)
_DOTNET_MIN_VERSION = (6, 0, 0)
_JAVA_MIN_VERSION = (17, 0, 0)
_README_PATH = "README.md"


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Confirm the documented Basilisk toolchain and source tree are present."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the tool versions and the source directories.

		python3 must be at least 3.6, dotnet at least 6, and java and javac at least 17. make must
		be on PATH. The README, the local Dafny source and the basilisk and kondo directories must
		exist. dotnet is also found in ~/.dotnet, where dotnet-install.sh puts it, and python3 is
		the first one of at least 3.6, on PATH or in a venv, as tool_lookup describes.
		"""
		return (
			tool_version_check(
				name="python3_version",
				finder=ToolFinder(
					"python3",
					workspace=self.runtime_path(),
					probe=python_probe((), min_version=_PYTHON_MIN_VERSION[:2]),
				),
				args=("--version",),
				min_version=_PYTHON_MIN_VERSION,
			),
			tool_version_check(
				name="dotnet_version",
				finder=ToolFinder("dotnet", workspace=self.runtime_path()),
				args=("--version",),
				min_version=_DOTNET_MIN_VERSION,
			),
			self.version_check(
				name="java_version",
				cmd=("java", "-version"),
				min_version=_JAVA_MIN_VERSION,
			),
			self.version_check(
				name="javac_version",
				cmd=("javac", "-version"),
				min_version=_JAVA_MIN_VERSION,
			),
			self.command_check(
				name="make_available",
				cmd=("sh", "-lc", "command -v make"),
				timeout_seconds=30.0,
			),
			self.path_check(
				name="readme_exists",
				path=self.runtime_path(_README_PATH),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="local_dafny_source",
				path=self.runtime_path(DAFNY_DIR),
				kind=PathKind.DIRECTORY,
			),
			self.path_check(
				name="basilisk_protocols_source",
				path=self.runtime_path("basilisk"),
				kind=PathKind.DIRECTORY,
			),
			self.path_check(
				name="kondo_comparison_source",
				path=self.runtime_path("kondo"),
				kind=PathKind.DIRECTORY,
			),
		)
