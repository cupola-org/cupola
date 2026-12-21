from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .consts import ICEMU_SOURCE_PATH, LLVM_DOWNLOADED_SOURCES, LLVM_VERSION, RELEASE_CLANG_PATH


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Confirm the agent fetched the ICEmu submodule and the LLVM downloads the build needs."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks for the ICEmu submodule, the downloaded LLVM sources and the LLVM
		release binaries.

		The repository tracks the patched LLVM tree but not the sources and binaries that
		llvm/download.sh adds, so each of these needs the agent's download. The release clang must
		run and report LLVM_VERSION.
		"""
		checks: list[BaseCheck] = [
			self.path_check(
				name="icemu_submodule",
				path=self.runtime_path(ICEMU_SOURCE_PATH),
				kind=PathKind.FILE,
			)
		]
		checks.extend(
			self.path_check(
				name=f"downloaded_llvm_{name}",
				path=self.runtime_path(relative),
				kind=PathKind.FILE,
			)
			for name, relative in LLVM_DOWNLOADED_SOURCES
		)
		checks.append(
			self.command_check(
				name="llvm_release_clang",
				cmd=(RELEASE_CLANG_PATH, "--version"),
				timeout_seconds=60.0,
				signature=f"clang version {LLVM_VERSION}",
			)
		)
		return tuple(checks)
