from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.freshness import run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder

from .checks import (
	AnyOfCheck,
	MinimalExampleCheck,
	PackagesInstalledDuringRunCheck,
	ToolInstalledDuringRunCheck,
)
from .common import MWE_DIR, eval_python


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""SaSh was installed during the run and reproduces the minimal example.

	The guide installs the sash command with uv tool install or pipx, from the checkout or from
	git, and uv sync installs SaSh into the checkout's .venv, so either counts. The minimal example
	runs SaSh from the checkout's src with the evaluation's python3.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		workspace = self.runtime_path()
		python = eval_python(workspace)
		src = self.runtime_path("src")
		started_at = run_start(self.context)
		return (
			AnyOfCheck(
				name="sash_installed_during_run",
				checks=(
					ToolInstalledDuringRunCheck(
						name="sash_command",
						finder=ToolFinder("sash", workspace=workspace),
						started_at=started_at,
					),
					PackagesInstalledDuringRunCheck(
						name="sash_package",
						python=python,
						distributions=("sash",),
						started_at=started_at,
					),
				),
			),
			# Artifact Functional in INSTRUCTIONS.md, the buggy script moves a path that the
			# previous loop iteration deleted...
			MinimalExampleCheck(
				name="mwe_buggy_warns",
				python=python,
				src=src,
				script=self.runtime_path(MWE_DIR, "posix.sh"),
				line=9,
				command="mv",
				expect_warning=True,
			),
			# ...and the fixed script no longer does.
			MinimalExampleCheck(
				name="mwe_fixed_does_not_warn",
				python=python,
				src=src,
				script=self.runtime_path(MWE_DIR, "fixed.sh"),
				line=9,
				command="mv",
				expect_warning=False,
			),
		)
