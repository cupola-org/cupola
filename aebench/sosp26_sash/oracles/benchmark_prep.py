from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck

from .checks import BenchmarkSetCheck, InputsUnchangedCheck
from .common import (
	BENCHMARK_INPUTS_REF,
	KOALA_CSV,
	MAIN_CSV,
	RESULTS_DIR,
	SWEEP_MODES,
	SWEEP_TIMEOUTS,
	load_ref_rows,
	sweep_csv,
)


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""The run analyzed the full, unchanged benchmark sets.

	The benchmarks ship with the checkout, so the work of this phase is choosing the full sets
	of INSTRUCTIONS.md's Results Reproduced over its quick runs, which the result CSVs show.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		inputs = json.loads(self.ref_path(BENCHMARK_INPUTS_REF).read_text(encoding="utf-8"))

		def benchmark_set(label: str, rels: Sequence[str]) -> BenchmarkSetCheck:
			return BenchmarkSetCheck(
				name=f"{label.replace(' ', '_')}_benchmarks",
				label=label,
				paths={rel: self.workspace_path(RESULTS_DIR, rel) for rel in rels},
				expected={rel: frozenset(load_ref_rows(self.ref_path(), rel)) for rel in rels},
			)

		sweep = [sweep_csv(t, mode) for t in SWEEP_TIMEOUTS for mode in SWEEP_MODES]
		return (
			InputsUnchangedCheck(
				name="benchmark_inputs_unchanged",
				root=self.workspace_path(),
				expected=inputs["sha256"],
			),
			benchmark_set("main eval", [MAIN_CSV]),
			benchmark_set("timeout sweep", sweep),
			benchmark_set("koala", [KOALA_CSV]),
		)
