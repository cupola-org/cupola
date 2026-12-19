from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check

from .consts import DAFNY_DIR

_DAFNY_SMOKE_SIGNATURE = "Dafny program verifier finished with 1 verified, 0 errors"


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Validate the built Dafny and Basilisk driver with a quick real verifier run.

	The Dafny script finds dotnet on PATH, so the check puts the directory of the dotnet that
	tool_lookup finds first on PATH, for example ~/.dotnet.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		return (
			tool_command_check(
				name="dafny_smoke_verification",
				finder=ToolFinder("dotnet", workspace=self.runtime_path()),
				cmd=("./Scripts/dafny", "/compile:0", "test.dfy"),
				cwd=self.runtime_path(DAFNY_DIR),
				timeout_seconds=180.0,
				signature=_DAFNY_SMOKE_SIGNATURE,
			),
		)
