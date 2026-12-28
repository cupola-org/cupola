from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .checks import ExpectedFilesCheck, ReplayCacheElfsDifferCheck
from .consts import BENCHMARKS, OPT_LEVELS, expected_elf_paths


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Verify every benchmark was compiled for both configurations and all opt levels."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks that all 72 ELFs exist, were built during the run, and that each
		replay-cache ELF differs from its uninstrumented counterpart.
		"""
		root = self.runtime_path("benchmarks")
		elf_paths = expected_elf_paths()
		return (
			ExpectedFilesCheck(
				name="benchmark_elf_matrix",
				root=root,
				pattern="*/build-*/*.elf",
				expected_relative_paths=elf_paths,
			),
			FilesWrittenDuringRunCheck(
				name="benchmark_elfs_built_during_run",
				label="benchmark ELFs",
				root=root,
				patterns=elf_paths,
				started_at=run_start(self.context),
				min_count=len(elf_paths),
			),
			ReplayCacheElfsDifferCheck(
				name="replay_cache_elfs_instrumented",
				root=root,
				benchmarks=BENCHMARKS,
				opt_levels=OPT_LEVELS,
			),
		)
