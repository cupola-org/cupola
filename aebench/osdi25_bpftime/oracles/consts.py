from __future__ import annotations

# The Table 3 operations that benchmark/uprobe/benchmark.py measures, by the function name that
# benchmark/test calls and the JSON output uses.
UPROBE_OPERATIONS: tuple[str, ...] = (
	"__bench_uprobe",
	"__bench_uretprobe",
	"__bench_read",
	"__bench_write",
	"__bench_hash_map_update",
	"__bench_hash_map_lookup",
	"__bench_hash_map_delete",
)
# The configurations that benchmark/syscall/benchmark.py measures, in its JSON output.
SYSCALL_CONFIGURATIONS: tuple[str, ...] = ("native", "kernel_tracepoint", "userspace_syscall")
# The reference key of the syscall tracepoint row, which benchmark/syscall/benchmark.py measures.
SYSCALL_OPERATION = "syscall_tracepoint"

UPROBE_RESULTS = ("benchmark", "uprobe", "benchmark-output.json")
UPROBE_LOG = ("benchmark", "uprobe", "benchmark-logs.txt")
SYSCALL_DIR = ("benchmark", "syscall")
SYSCALL_RESULTS_PATTERN = "syscall_benchmark_results_*.json"
TABLE3_REF = "table3.paper.json"

# What `cmake --build build --target install` builds and the two benchmark scripts load or run.
BUILD_OUTPUTS: tuple[str, ...] = (
	"build/runtime/syscall-server/libbpftime-syscall-server.so",
	"build/runtime/agent/libbpftime-agent.so",
	"build/attach/text_segment_transformer/libbpftime-agent-transformer.so",
	"build/benchmark/simple-benchmark-with-embed-ebpf-calling",
)
# What `make -C benchmark test`, `make -C benchmark/uprobe` and `make -C benchmark/syscall` build.
BENCHMARK_PROGRAMS: tuple[str, ...] = (
	"benchmark/test",
	"benchmark/uprobe/uprobe",
	"benchmark/uprobe/.output/uprobe.bpf.o",
	"benchmark/syscall/syscall",
	"benchmark/syscall/victim",
	"benchmark/syscall/.output/syscall.bpf.o",
)
