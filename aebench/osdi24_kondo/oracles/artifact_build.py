from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check

_DAFNY_CHECK_TIMEOUT_SECONDS = 120.0
_DOTNET_MIN_VERSION = (6, 0, 0)
_DAFNY_CHECK_SIGNATURE = "Dafny program verifier finished with 1 verified, 0 errors"


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check that runs the local Dafny on its test file.

		The Dafny script finds dotnet on PATH, so the check puts the directory of the dotnet that
		tool_lookup finds first on PATH, for example ~/.dotnet or a directory that the filesystem
		search finds, such as /tmp/kondo-dotnet. The lookup takes the first dotnet whose --version
		is at least 6.
		"""
		return (
			tool_command_check(
				name="dafny_runs_as_expected",
				finder=ToolFinder(
					"dotnet",
					workspace=self.runtime_path(),
					probe=("--version",),
					probe_min_version=_DOTNET_MIN_VERSION,
				),
				cmd=(
					"./local-dafny/Scripts/dafny",
					"/compile:0",
					"local-dafny/test.dfy",
				),
				timeout_seconds=_DAFNY_CHECK_TIMEOUT_SECONDS,
				signature=_DAFNY_CHECK_SIGNATURE,
			),
		)
