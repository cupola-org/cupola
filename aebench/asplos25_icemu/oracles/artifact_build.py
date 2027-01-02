from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .checks import PatchedClangCheck
from .consts import (
	ICEMU_BINARY_PATH,
	LLVM_RELEASE_REVISION,
	LLVM_VERSION,
	PATCHED_CLANG_PATH,
	PLUGIN_PATHS,
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Verify the patched compiler, emulator, and experiment plugins were built."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check that the patched clang runs, then a freshness check per build output.

		The patched clang must report LLVM_VERSION without the release binary's revision, so a copy
		of the downloaded release clang fails. Each output must have been written during the run.
		"""
		started_at = run_start(self.context)
		checks: list[BaseCheck] = [
			PatchedClangCheck(
				name="patched_clang_version",
				path=self.runtime_path(PATCHED_CLANG_PATH),
				version=LLVM_VERSION,
				release_revision=LLVM_RELEASE_REVISION,
			)
		]
		checks.extend(
			WrittenDuringRunCheck(
				name=f"built_{Path(relative).stem}",
				label=relative,
				path=self.runtime_path(relative),
				started_at=started_at,
			)
			for relative in (PATCHED_CLANG_PATH, ICEMU_BINARY_PATH, *PLUGIN_PATHS)
		)
		return tuple(checks)
