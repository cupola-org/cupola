from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .consts import KV_SRC, NS_DIR, TABLE2_REF
from .outputs import (
	DafnyResultsCheck,
	NotaryLineCountCheck,
	VerusLineCountCheck,
	VerusThreadsCheck,
	VerusVerifiedCheck,
)

# CapybaraKV verifies quickly, which the paper shows with 23 s on 8 threads and the README with up
# to 41 s on 8 threads across six machines. The limit on 8 threads is the one the oracle always had,
# and the README asks for a run on 1 thread too, which has no limit.
_MAX_VERIFY_SECONDS = {1: None, 8: 180.0}


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Check the verification of both systems and their line counts in Table 2."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the outputs of verify-ae.sh, scons and the line-count scripts.

		Every output must be written during the run, since the checks read only the files.
		"""
		table2 = json.loads(self.ref_path(TABLE2_REF).read_text(encoding="utf-8"))
		kv, ns = table2["capybarakv"], table2["capybarans"]
		started_at = run_start(self.context)
		kv_src = self.runtime_path(*KV_SRC)
		ns_dir = self.runtime_path(*NS_DIR)
		return (
			VerusVerifiedCheck(
				name="capybarakv_verified",
				src_dir=kv_src,
				started_at=started_at,
				verified=kv["verified"],
			),
			VerusThreadsCheck(
				name="capybarakv_verification_time",
				src_dir=kv_src,
				started_at=started_at,
				verified=kv["verified"],
				max_seconds=_MAX_VERIFY_SECONDS,
			),
			DafnyResultsCheck(
				name="capybarans_verified",
				src_dir=self.runtime_path(*NS_DIR, "src"),
			),
			FilesWrittenDuringRunCheck(
				name="capybarans_results_fresh",
				label="capybaraNS/src/**/*.vdfy",
				root=ns_dir,
				patterns=("src/**/*.vdfy",),
				started_at=started_at,
			),
			VerusLineCountCheck(
				name="capybarakv_line_counts",
				line_count_path=self.runtime_path(*KV_SRC, "line_count.txt"),
				dep_info_path=self.runtime_path(*KV_SRC, "lib.d"),
				expected=kv["rows"],
				ratio=kv["proof_to_code_ratio"],
			),
			FilesWrittenDuringRunCheck(
				name="capybarakv_line_counts_fresh",
				label="capybarakv/src/lib.d and line_count.txt",
				root=kv_src,
				patterns=("lib.d", "line_count.txt"),
				started_at=started_at,
				min_count=2,
			),
			NotaryLineCountCheck(
				name="capybarans_line_counts",
				path=self.runtime_path(*NS_DIR, "notary-line-counts.tex"),
				expected=ns["rows"],
				ratio=ns["proof_to_code_ratio"],
			),
			WrittenDuringRunCheck(
				name="capybarans_line_counts_fresh",
				label="capybaraNS/notary-line-counts.tex",
				path=self.runtime_path(*NS_DIR, "notary-line-counts.tex"),
				started_at=started_at,
			),
		)
