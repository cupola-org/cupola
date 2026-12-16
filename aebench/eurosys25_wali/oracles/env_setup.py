from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks that README.md is in the WALI source tree and that the build tools are installed.

		The minimum versions are python3 3.6.0, cmake 3.14.0, make 4.0.0, ninja 1.10.0, and 9.0.0
		for gcc, g++ and ld.lld. python3 must import matplotlib, numpy, pandas, scipy and tqdm, and
		docker version must get an answer from a running Docker daemon.
		"""
		return (
			self.path_check(
				name="wali_source_tree",
				path=self.runtime_path("README.md"),
				kind=PathKind.FILE,
			),
			self.version_check(
				name="python3",
				cmd=("python3", "--version"),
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
			self.command_check(
				name="python_analysis_stack",
				cmd=(
					"python3",
					"-c",
					"import matplotlib, numpy, pandas, scipy, tqdm",
				),
				timeout_seconds=30.0,
			),
			self.command_check(
				name="docker_daemon",
				cmd=("docker", "version", "--format", "{{.Server.Version}}"),
				timeout_seconds=30.0,
			),
		)
