from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .consts import BENCHMARKS, SPEC_SCRIPTS


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Verify each selected benchmark is staged and runnable inside the koala image.

	Paths are relative to the koala target's working_dir, /koala, which is the WORKDIR of the
	Dockerfile at the upstream commit. Koala's Dockerfile installs the dependencies but does not fetch
	inputs, since main.sh fetches them at run time. So this checks that the benchmark sources are
	present, and experiment_runs covers input correctness.

	It checks the benchmark directory and its five Koala support scripts, install.sh, fetch.sh,
	execute.sh, validate.sh and clean.sh, which every set has. A scripts/ subdirectory is not
	required. 10 sets keep their computation in scripts/, but ci-cd uses riker/ and makeself/.
	experiment_runs runs the computation scripts through execute.sh.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		checks: list[BaseCheck] = []

		for bench in BENCHMARKS:
			checks.append(
				self.path_check(
					name=f"{bench}_dir",
					path=self.runtime_path(bench),
					kind=PathKind.DIRECTORY,
				)
			)
			for script in SPEC_SCRIPTS:
				checks.append(
					self.path_check(
						name=f"{bench}_{script}",
						path=self.runtime_path(bench, script),
						kind=PathKind.FILE,
					)
				)

		return tuple(checks)
