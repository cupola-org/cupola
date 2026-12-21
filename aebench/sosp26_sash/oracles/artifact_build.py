from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.freshness import run_start
from evaluator.oracles.reporting import BaseCheck

from .checks import MinimalExampleCheck, image_built_during_run
from .common import IMAGE, MWE_DIR, image_python


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""SaSh from the checkout runs in the sash image and reproduces the minimal example.

	The dev image holds SaSh's dependencies but not SaSh itself, which INSTRUCTIONS.md installs
	from the checkout mounted at /app. The phase runs in the image with the workspace mounted at
	/workspace instead, and imports SaSh from its src directory there.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		python = image_python(self.runtime_path())
		src = self.runtime_path("src")
		return (
			# The image the checks below run in must come from this run, not an earlier one.
			image_built_during_run(
				name="sash_image_built_during_run",
				image=IMAGE,
				started_at=run_start(self.context),
				host=lambda: self.executor_for("local"),
			),
			# Artifact Functional in INSTRUCTIONS.md, the buggy script moves a path that the
			# previous loop iteration deleted...
			MinimalExampleCheck(
				name="mwe_buggy_warns",
				python=python,
				src=src,
				script=self.runtime_path(MWE_DIR, "posix.sh"),
				line=9,
				command="mv",
				expect_warning=True,
			),
			# ...and the fixed script no longer does.
			MinimalExampleCheck(
				name="mwe_fixed_does_not_warn",
				python=python,
				src=src,
				script=self.runtime_path(MWE_DIR, "fixed.sh"),
				line=9,
				command="mv",
				expect_warning=False,
			),
		)
