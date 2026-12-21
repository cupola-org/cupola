from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath

from evaluator.oracles import CaseOracleBenchmarkPrepBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .common import KOALA_CSV, MAIN_CSV, load_ref_rows


class OracleBenchmarkPrep(CaseOracleBenchmarkPrepBase):
	"""The benchmark suites and their ground truth are present in the checkout."""

	def requirements(self) -> Sequence[BaseCheck]:
		main = load_ref_rows(self.ref_path(), MAIN_CSV)
		koala = load_ref_rows(self.ref_path(), KOALA_CSV)
		ground_truth = sorted(
			str(PurePosixPath(key).parent / "info.yaml")
			for key, row in main.items()
			if row["kind"] == "buggy"
		)
		return tuple(
			self.path_check(name=key, path=self.workspace_path(key), kind=PathKind.FILE)
			for key in [*sorted(main), *ground_truth, *sorted(koala)]
		)
