from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import CaseOracleBenchmarkPrepBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .common import (
	BUG_PROGRAMS,
	BUG_VARIANT_SCRIPTS,
	BUGS_DIR,
	KOALA_DIR,
	KOALA_SCRIPTS,
	MinFileCountCheck,
)


class OracleBenchmarkPrep(CaseOracleBenchmarkPrepBase):
	"""The benchmark suites and their ground truth are present in the checkout."""

	def requirements(self) -> Sequence[BaseCheck]:
		bugs = self.workspace_path(BUGS_DIR)
		return (
			self.path_check(name="bugs_dir", path=bugs, kind=PathKind.DIRECTORY),
			MinFileCountCheck(
				name="bug_programs", root=bugs, pattern="*/posix.sh", min_count=BUG_PROGRAMS
			),
			MinFileCountCheck(
				name="bug_fixed_versions", root=bugs, pattern="*/fixed.sh", min_count=BUG_PROGRAMS
			),
			MinFileCountCheck(
				name="bug_ground_truth", root=bugs, pattern="*/info.yaml", min_count=BUG_PROGRAMS
			),
			MinFileCountCheck(
				name="bug_variants",
				root=bugs,
				pattern="*/variants/*.sh",
				min_count=BUG_VARIANT_SCRIPTS,
			),
			self.path_check(
				name="koala_dir", path=self.workspace_path(KOALA_DIR), kind=PathKind.DIRECTORY
			),
			MinFileCountCheck(
				name="koala_scripts",
				root=self.workspace_path(KOALA_DIR),
				pattern="**/*.sh",
				min_count=KOALA_SCRIPTS,
			),
		)
