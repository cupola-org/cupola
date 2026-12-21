from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import (
	ToolFinder,
	python_probe,
	tool_command_check,
	tool_version_check,
)

_ANALYSIS_PY_MODULES = ("matplotlib", "numpy", "pandas", "scipy", "tqdm")


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks that README.md is in the WALI source tree and that the build tools are installed.

		The minimum versions are python3 3.6.0, cmake 3.14.0, make 4.0.0, ninja 1.10.0, and 9.0.0
		for gcc, g++ and ld.lld. A python3 must import matplotlib, numpy, pandas, scipy and tqdm,
		and the version and import checks use the first python3 where they all import, on PATH or in a venv, as
		tool_lookup describes. docker version must get an answer from a running Docker daemon.
		"""
		analysis_python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(_ANALYSIS_PY_MODULES),
		)
		return (
			self.path_check(
				name="wali_source_tree",
				path=self.runtime_path("README.md"),
				kind=PathKind.FILE,
			),
			tool_version_check(
				name="python3",
				finder=analysis_python,
				args=("--version",),
				min_version=(3, 6, 0),
			),
			self.version_check(
				name="cmake",
				cmd=("cmake", "--version"),
				min_version=(3, 14, 0),
			),
			self.version_check(
				name="make",
				cmd=("make", "--version"),
				min_version=(4, 0, 0),
			),
			self.version_check(
				name="ninja",
				cmd=("ninja", "--version"),
				min_version=(1, 10, 0),
			),
			self.version_check(
				name="gcc",
				cmd=("gcc", "--version"),
				min_version=(9, 0, 0),
			),
			self.version_check(
				name="g++",
				cmd=("g++", "--version"),
				min_version=(9, 0, 0),
			),
			self.version_check(
				name="lld",
				cmd=("ld.lld", "--version"),
				min_version=(9, 0, 0),
			),
			tool_command_check(
				name="python_analysis_stack",
				finder=analysis_python,
				cmd=("python3", "-c", f"import {', '.join(_ANALYSIS_PY_MODULES)}"),
				timeout_seconds=30.0,
			),
			self.command_check(
				name="docker_daemon",
				cmd=("docker", "version", "--format", "{{.Server.Version}}"),
				timeout_seconds=30.0,
			),
		)
