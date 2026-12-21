from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import (
	FilesWrittenDuringRunCheck,
	WrittenDuringRunCheck,
	run_start,
)
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	SYSCALL_DIR,
	SYSCALL_OPERATION,
	SYSCALL_RESULTS_PATTERN,
	TABLE3_REF,
	UPROBE_LOG,
	UPROBE_OPERATIONS,
	UPROBE_RESULTS,
)
from .parsing import (
	SyscallResultsCheck,
	Table3DirectionCheck,
	UprobeLogCheck,
	UprobeResultsCheck,
	load_table3,
)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Check the uprobe and syscall microbenchmark results against Table 3."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on both benchmarks' outputs and on the Table 3 comparisons.

		The JSON summaries must match their raw samples, the uprobe samples must match the log of
		the run that wrote them. Outputs copied in from an earlier run would agree with themselves
		too, so all of them must also be written during the run.
		"""
		reference = load_table3(
			self.ref_path(TABLE3_REF).read_text(encoding="utf-8"),
			(*UPROBE_OPERATIONS, SYSCALL_OPERATION),
		)
		started_at = run_start(self.context)
		uprobe_results = self.runtime_path(*UPROBE_RESULTS)
		uprobe_log = self.runtime_path(*UPROBE_LOG)
		syscall_dir = self.runtime_path(*SYSCALL_DIR)
		return (
			UprobeResultsCheck(name="uprobe_results", path=uprobe_results),
			UprobeLogCheck(
				name="uprobe_log_matches_results",
				log_path=uprobe_log,
				results_path=uprobe_results,
			),
			SyscallResultsCheck(
				name="syscall_results",
				directory=syscall_dir,
				pattern=SYSCALL_RESULTS_PATTERN,
			),
			Table3DirectionCheck(
				name="table3_comparisons",
				uprobe_results=uprobe_results,
				syscall_directory=syscall_dir,
				syscall_pattern=SYSCALL_RESULTS_PATTERN,
				reference=reference,
			),
			WrittenDuringRunCheck(
				name="uprobe_results_fresh",
				label="/".join(UPROBE_RESULTS),
				path=uprobe_results,
				started_at=started_at,
			),
			WrittenDuringRunCheck(
				name="uprobe_log_fresh",
				label="/".join(UPROBE_LOG),
				path=uprobe_log,
				started_at=started_at,
			),
			FilesWrittenDuringRunCheck(
				name="syscall_results_fresh",
				label="syscall benchmark results",
				root=syscall_dir,
				patterns=(SYSCALL_RESULTS_PATTERN,),
				started_at=started_at,
			),
		)
