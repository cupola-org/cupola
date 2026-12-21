from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck

from .consts import BENCHMARK_PROGRAMS

_UPROBE_OBJECT = "benchmark/uprobe/.output/uprobe.bpf.o"


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Check the benchmark programs that the two benchmark scripts start."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check for each benchmark program, and runs the two that need no privileges.

		benchmark/test runs its Table 3 functions without probes, and the embedded VM benchmark
		runs the compiled uprobe programs in bpftime's VM, so together they show that the
		victim, the BPF object and the build work without kernel eBPF.
		"""
		workspace = self.runtime_path()
		return (
			*(
				self.path_check(
					name=f"prepared_{path.replace('/', '_').replace('.', '_').strip('_')}",
					path=self.runtime_path(path),
					kind=PathKind.FILE,
				)
				for path in BENCHMARK_PROGRAMS
			),
			self.command_check(
				name="benchmark_victim_runs",
				cmd=("benchmark/test", "1", "1000"),
				cwd=workspace,
				signature="Benchmarking __bench_hash_map_lookup",
				timeout_seconds=120.0,
			),
			self.command_check(
				name="embedded_vm_runs_uprobe_programs",
				cmd=(
					"build/benchmark/simple-benchmark-with-embed-ebpf-calling",
					_UPROBE_OBJECT,
					_UPROBE_OBJECT,
				),
				cwd=workspace,
				signature="avg function elapse time",
				timeout_seconds=120.0,
			),
		)
