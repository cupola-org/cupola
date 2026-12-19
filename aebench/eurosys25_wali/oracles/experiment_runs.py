from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import NoShippedCopiesCheck
from evaluator.oracles.reporting import BaseCheck

from .consts import EXPERIMENT_DIR, SHIPPED_OUTPUTS_REF
from .parsing import (
	BenchmarkLogCheck,
	BenchmarkResultsCheck,
	PdfOutputsCheck,
	PortabilityLogCheck,
	WasiLayeringLogCheck,
)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		shipped = json.loads(self.ref_path(SHIPPED_OUTPUTS_REF).read_text(encoding="utf-8"))
		return (
			PortabilityLogCheck(
				name="ported_applications",
				path=self.runtime_path("evaluation", "portability.log"),
			),
			WasiLayeringLogCheck(
				name="libuvwasi_tests",
				path=self.runtime_path("evaluation", "libuvwasi-tests.log"),
			),
			BenchmarkLogCheck(
				name="benchmark_modes",
				path=self.runtime_path(EXPERIMENT_DIR, "benchmark.log"),
			),
			BenchmarkResultsCheck(
				name="benchmark_results",
				results_dir=self.runtime_path(EXPERIMENT_DIR, "results"),
				reference_path=self.ref_path("evaluation.ref.json"),
			),
			PdfOutputsCheck(
				name="generated_benchmark_figures",
				paths=(
					self.runtime_path(EXPERIMENT_DIR, "figures", "memory.pdf"),
					self.runtime_path(EXPERIMENT_DIR, "figures", "runtime_a.pdf"),
					self.runtime_path(EXPERIMENT_DIR, "figures", "runtime_b.pdf"),
					self.runtime_path(EXPERIMENT_DIR, "figures", "runtime_c.pdf"),
				),
			),
			# The data repository ships its raw results, summary CSVs and figures, so a copy of
			# them would pass the checks above.
			NoShippedCopiesCheck(
				name="outputs_differ_from_shipped",
				root=self.runtime_path(EXPERIMENT_DIR),
				shipped=shipped["files"],
			),
		)
