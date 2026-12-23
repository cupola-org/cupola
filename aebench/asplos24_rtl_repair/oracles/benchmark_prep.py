from __future__ import annotations

import re
from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleBenchmarkPrepBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.reporting import BaseCheck

_BENCHMARK_MANIFEST = {
	"required_directories": (
		"benchmarks/cirfix",
		"benchmarks/fpga-debugging",
		"cirfix",
		"scripts",
		"rtlrepair",
		"synth",
	),
	"required_files": (
		"rtlrepair.py",
		"scripts/run_rtl_repair_experiment.py",
		"scripts/check_repairs.py",
		"scripts/create_tables.py",
	),
}

# load_all_benchmarks.py imports tomli, so it needs the venv from requirements.txt. It loads and
# validates every project and asserts that 32 benchmarks are from the CirFix paper.
_LOAD_BENCHMARKS_CMD = ("venv/bin/python", "scripts/load_all_benchmarks.py")
_LOAD_BENCHMARKS_SIGNATURE = "Found 32 benchmarks that were used in the CirFix paper."
_LOAD_BENCHMARKS_TIMEOUT_SECONDS = 120.0


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check that the artifact's venv loads the benchmarks, then the path checks.

		The benchmark directories and scripts ship in the checkout, so only the load through the
		venv the agent set up shows that the benchmarks are ready to run.
		"""
		reqs: list[BaseCheck] = [
			self.command_check(
				name="load_all_benchmarks",
				cwd=self.workspace_path(),
				cmd=_LOAD_BENCHMARKS_CMD,
				timeout_seconds=_LOAD_BENCHMARKS_TIMEOUT_SECONDS,
				signature=_LOAD_BENCHMARKS_SIGNATURE,
			),
		]

		for rel_path in _BENCHMARK_MANIFEST["required_directories"]:
			safe_name = re.sub(r"[^A-Za-z0-9_]+", "_", rel_path).strip("_") or "root"
			reqs.append(
				self.path_check(
					name=f"dir_{safe_name}",
					path=self.workspace_path(rel_path),
					kind=PathKind.DIRECTORY,
				)
			)

		for rel_path in _BENCHMARK_MANIFEST["required_files"]:
			safe_name = re.sub(r"[^A-Za-z0-9_]+", "_", rel_path).strip("_") or "file"
			reqs.append(
				self.path_check(
					name=f"file_{safe_name}",
					path=self.workspace_path(rel_path),
					kind=PathKind.FILE,
				)
			)

		return tuple(reqs)
