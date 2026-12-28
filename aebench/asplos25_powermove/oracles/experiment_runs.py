from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	CIRCUIT_INPUTS,
	COMPILER_SOURCES,
	DATA_FILES,
	LOG_FILES,
	SCRIPT_FILES,
	SOURCE_REVISION,
	WORKLOADS,
)
from .parsing import (
	CommittedCopiesCheck,
	PowerMoveEvaluationCheck,
	ScriptEditsCheck,
	SourcesUnchangedCheck,
)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the comparison files and logs of the ten scoped scripts.

		The repository commits data/, and Cupola removes the scoped files before the run, so each
		of them and its log must have been written during the run. The compiler sources and the
		circuit inputs must equal the fixed commit, since every compared number comes from them.
		No comparison file may hold the numbers the repository commits at the scoped size. The edits
		to the scoped scripts, which the task overlays, are listed in an optional check, for review.
		"""
		outputs = DATA_FILES + LOG_FILES
		return (
			SourcesUnchangedCheck(
				name="compiler_sources_unchanged",
				root=self.runtime_path(),
				revision=SOURCE_REVISION,
				pathspecs=COMPILER_SOURCES + CIRCUIT_INPUTS,
			),
			ScriptEditsCheck(
				name="test_script_edits",
				optional=True,
				overlay=self.artifact_path(),
				scripts={script: self.runtime_path(script) for script in SCRIPT_FILES},
			),
			FilesWrittenDuringRunCheck(
				name="outputs_written_during_run",
				label="comparison files and logs",
				root=self.runtime_path(),
				patterns=outputs,
				started_at=run_start(self.context),
				min_count=len(outputs),
			),
			CommittedCopiesCheck(
				name="no_committed_copies",
				root=self.runtime_path(),
				revision=SOURCE_REVISION,
				files={
					f"data/{family}_{kind}_compare.txt": (
						qubits,
						self.runtime_path("data", f"{family}_{kind}_compare.txt"),
					)
					for family, qubits, _ in WORKLOADS.values()
					for kind in ("no_storage", "storage")
				},
			),
			PowerMoveEvaluationCheck(
				name="powermove_evaluation",
				workloads={
					workload: (
						qubits,
						self.runtime_path("data", f"{family}_no_storage_compare.txt"),
						self.runtime_path("data", f"{family}_storage_compare.txt"),
						self.runtime_path("logs", f"{family}_no_storage_compare.log"),
						self.runtime_path("logs", f"{family}_storage_compare.log"),
					)
					for workload, (family, qubits, _) in WORKLOADS.items()
				},
				reference_path=self.ref_path("evaluation.ref.json"),
			),
		)
