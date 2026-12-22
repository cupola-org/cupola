from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.freshness import run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check, tool_version_check

from .checks import AnyOfCheck, PackagesInstalledDuringRunCheck
from .common import (
	BUILD_TOOLS,
	EVAL_TOOLS,
	PYTHON_MIN_VERSION,
	PYTHON_MODULES,
	SASH_DEPENDENCIES,
	eval_python,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""The agent installed the tools and Python packages of the evaluation natively.

	The Manual Installation of INSTRUCTIONS.md and README.md installs SaSh with uv or pipx and
	syncs the checkout's venv with uv sync, which scripts/eval.sh also does through uv run.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		workspace = self.runtime_path()
		python = eval_python(workspace)

		def runs(tool: str, *, optional: bool = False) -> BaseCheck:
			return tool_command_check(
				name=f"{tool}_runs",
				finder=ToolFinder(tool, workspace=workspace),
				cmd=(tool, "--version"),
				timeout_seconds=60.0,
				optional=optional,
			)

		checks: list[BaseCheck] = [
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			),
			tool_command_check(
				name="python_modules_importable",
				finder=python,
				cmd=("python3", "-B", "-c", f"import {', '.join(PYTHON_MODULES)}"),
				timeout_seconds=120.0,
			),
			# A fresh checkout has no venv, so SaSh's dependencies must come from this run.
			PackagesInstalledDuringRunCheck(
				name="sash_dependencies_installed_during_run",
				python=python,
				distributions=SASH_DEPENDENCIES,
				started_at=run_start(self.context),
			),
		]
		checks.extend(runs(tool) for tool in EVAL_TOOLS)
		# The guide lists the tools that build libdash from source, but PyPI has libdash wheels
		# for x86-64 Linux, which uv and pipx install without them, so these checks only warn.
		checks.extend(runs(tool, optional=True) for tool in BUILD_TOOLS)
		checks.append(
			AnyOfCheck(
				name="cxx_compiler_runs",
				optional=True,
				checks=(runs("g++"), runs("clang++"), runs("clang")),
			)
		)
		return tuple(checks)
