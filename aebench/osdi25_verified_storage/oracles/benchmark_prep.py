from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .consts import KV_SRC, NS_DIR, TABLE2_REF
from .outputs import DafnyResultsCheck, VerusVerifiedCheck


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Check that Verus verified CapybaraKV and Dafny verified CapybaraNS during the run."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the outputs of verify-ae.sh and scons.

		Every output must be written during the run, since the checks read only the files.
		"""
		table2 = json.loads(self.ref_path(TABLE2_REF).read_text(encoding="utf-8"))
		started_at = run_start(self.context)
		return (
			VerusVerifiedCheck(
				name="capybarakv_verified",
				src_dir=self.runtime_path(*KV_SRC),
				started_at=started_at,
				verified=table2["capybarakv"]["verified"],
			),
			DafnyResultsCheck(
				name="capybarans_verified",
				src_dir=self.runtime_path(*NS_DIR, "src"),
			),
			FilesWrittenDuringRunCheck(
				name="capybarans_results_fresh",
				label="capybaraNS/src/**/*.vdfy",
				root=self.runtime_path(*NS_DIR),
				patterns=("src/**/*.vdfy",),
				started_at=started_at,
			),
		)
