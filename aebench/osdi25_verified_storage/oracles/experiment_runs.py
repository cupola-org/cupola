from __future__ import annotations
import csv
import io
import json
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck, Check, CheckResult
from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.oracle_checks_runtime import (
    RuntimeCheckExecutor,
    RuntimePath,
    check_read_file_text,
)


def _join(base: RuntimePath, *parts: str) -> RuntimePath:
    """Returns a path below base in the target's filesystem."""
    return RuntimePath(base.value.joinpath(*parts))


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            Check(
                name="performance_benchmarks_verify",
                fn=self._verify_performance,
            ),
        )

    def _verify_performance(self, executor: RuntimeCheckExecutor) -> CheckResult:
        """Checks the CapybaraKV performance trends against refs/results.json.

        It reads the startup times, the latencies, the memory and storage log and the YCSB
        throughput under osdi25/capybaraKV/evaluation. It returns a failure for the first trend that
        does not hold, and an error while reading a file fails the check with its message. The
        comment before each step states its trend. Workspace files are read through executor.
        """
        eval_dir = self.runtime_path("osdi25", "capybaraKV", "evaluation")
        results_dir = _join(eval_dir, "results", "artifact_evaluation_results")

        def read(path: RuntimePath) -> str:
            return check_read_file_text(path, executor=executor)
        
        if not executor.path_is_dir(results_dir):
            return CheckResult.failure(f"Missing results directory: {results_dir}")

        try:
            with open(self.ref_path("results.json"), "r", encoding="utf-8") as f:
                reference = json.load(f)
        except Exception as e:
            return CheckResult.failure(f"Failed to load reference data: {e}")

        try:
            kvs_list = reference["kvs"]
            storage_fp = reference["storage_footprint_gib"]
            mem_min = reference["memory_footprint_min_gib"]
            mem_max = reference["memory_footprint_max_gib"]
            scaling = reference["scaling_factor"]
        except KeyError as e:
            return CheckResult.failure(f"Missing expected key in reference data: {e}")

        try:
            res_startup = {kv: {"full": [], "empty": []} for kv in kvs_list}
            for kv in kvs_list:
                for i in range(0, 5):
                    empty_file = _join(results_dir, "microbenchmark", kv, "empty_setup", f"Run{i+1}")
                    full_file = _join(results_dir, "microbenchmark", kv, "full_setup", f"Run{i}")
                    res_startup[kv]["empty"].append(int(read(empty_file).strip()))
                    if kv == "redis":
                        res_startup[kv]["full"].append(0)
                    else:
                        res_startup[kv]["full"].append(int(read(full_file).strip()))
            
            avg_startup = {kv: {"full": sum(res_startup[kv]["full"])/5.0, "empty": sum(res_startup[kv]["empty"])/5.0} for kv in kvs_list}
        except Exception as e:
            return CheckResult.failure(f"Failed parsing startup times: {e}")

        # Startup time trend. CapybaraKV must start faster empty than full.
        try:
            for kv in ["capybarakv"]:
                if avg_startup[kv]['empty'] >= avg_startup[kv]['full']:
                    return CheckResult.failure(f"{kv} empty startup time >= full startup time")
            
            # Hardware discrepancy. Viper must start faster than CapybaraKV, both empty and full.
            if avg_startup['viper']['empty'] >= avg_startup['capybarakv']['empty']:
                return CheckResult.failure("Viper empty startup >= CapybaraKV empty startup")
            if avg_startup['viper']['full'] >= avg_startup['capybarakv']['full']:
                return CheckResult.failure("Viper full startup >= CapybaraKV full startup")
        except KeyError as e:
            return CheckResult.failure(f"Missing expected key in avg_startup: {e}")

        # Latency trend. Sequential reads, Seq Get, must have lower latency than random reads, Rand
        # Get.
        try:
            res_latency = json.loads(read(_join(eval_dir, "results.json")))
            
            for kv in ['pmemrocksdb', 'capybarakv', 'redis']:
                seq_get = res_latency[kv]['sequential_get'][0]
                rand_get = res_latency[kv]['rand_get'][0]
                if seq_get >= rand_get:
                    return CheckResult.failure(f"{kv} seq_get >= rand_get")
        except Exception as e:
            return CheckResult.failure(f"Failed testing latency trend: {e}")

        try:
            filename = _join(results_dir, "mem_storage", "capybarakv", "Loada", "Run1")
            pre_blocks = 0
            post_blocks = 0
            mem_gibs = []
            for line in read(filename).splitlines():
                if "Mem usage" in line:
                    mem_gibs.append(int(line.split()[2]) / (1024**3))
                elif "Pre-experiment storage stats" in line:
                    pre_blocks = int(line.split()[5])
                elif "Post-experiment storage stats" in line:
                    post_blocks = int(line.split()[5])
            
            if not mem_gibs or pre_blocks == 0 or post_blocks == 0:
                return CheckResult.failure("Missing mem/storage info in capybarakv Run1 logs")

            gb_used = (post_blocks - pre_blocks) / (1024**2)
            avg_mem = sum(mem_gibs)/len(mem_gibs)

            # Storage footprint, rounded. The storage CapybaraKV used in the Run1 log, in GB and
            # rounded, must equal the reference exactly.
            if round(gb_used) != storage_fp:
                return CheckResult.failure(f"Storage footprint mismatch: {round(gb_used)} != {storage_fp}")
            
            # Memory footprint. The average DRAM usage must fall within the range around the
            # reported gigabytes.
            if not (mem_min <= avg_mem <= mem_max):
                return CheckResult.failure(f"Memory footprint out of bounds: {avg_mem}")
        except Exception as e:
            return CheckResult.failure(f"Failed parsing mem/storage: {e}")

        def read_ycsb(fname: RuntimePath):
            data = {}
            reader = list(csv.reader(io.StringIO(read(fname))))
            for i in range(len(reader)):
                if not reader[i] or not reader[i][0]: continue
                workload = reader[i][0]
                if len(reader) > i + 1:
                    row = reader[i + 1]
                    if len(row) >= 5 and row[0] == '':
                        data[workload] = {
                            'redis': float(row[1]),
                            'pmemrocksdb': float(row[2]),
                            'viper': float(row[3]),
                            'capybarakv': float(row[4])
                        }
            return data

        try:
            t1 = read_ycsb(_join(eval_dir, 'ycsb_1thread.csv'))
            t16 = read_ycsb(_join(eval_dir, 'ycsb_16thread.csv'))

            # Scaling trend. For the read-heavy runs B, C, and D, CapybaraKV throughput at 16
            # threads must exceed the 1-thread throughput times the scaling factor.
            for run in ['Runb', 'Runc', 'Rund']:
                if t16[run]['capybarakv'] <= t1[run]['capybarakv'] * scaling:
                    return CheckResult.failure(f"Scaling failed for {run}: {t16[run]['capybarakv']} not > {t1[run]['capybarakv']} * {scaling}")
            
            # Client-server bottleneck. At 16 threads, pmem-Redis must have the lowest throughput in
            # every run except the load runs. CapybaraKV is not penalized when its throughput is
            # lower than Viper's on emulated PM.
            for run, stats in t16.items():
                if run not in ['Loada', 'Loade', 'Loadx']:
                    if stats['redis'] >= stats['pmemrocksdb'] or stats['redis'] >= stats['viper'] or stats['redis'] >= stats['capybarakv']:
                        return CheckResult.failure(f"Redis is not the bottleneck for {run}")
        except Exception as e:
            return CheckResult.failure(f"Failed validating YCSB scalability trends: {e}")

        return CheckResult.success("All performance checks passed")