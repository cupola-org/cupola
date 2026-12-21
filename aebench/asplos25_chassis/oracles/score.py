"""Validate reduced Chassis reports and score the authors' aggregate frontiers.

The experiment_runs phase runs this file as a script in the checkout, with a JSON argument that holds
the reference benchmark names, the Chassis revision and the evaluation targets. It imports the
artifact's infra/platforms package, so it never runs on the evaluator host.
"""

from __future__ import annotations

import json
import math
import os
import platform
import sys
from pathlib import Path

CLANG_FLAGS = {
	(opt,) + fast
	for opt in ("-O0", "-O1", "-O2", "-O3", "-Os", "-Oz")
	for fast in ((), ("-ffast-math",))
}
# The aggregate speedups at equal or lower error that reproduce the paper's claims, which come from
# 547 benchmarks on the authors' machine. Section 6.2 reports 3.5x over Clang, and the plots that
# ASPLOS25.md shows for the reduced evaluation on four machines show more, so 2x leaves room for
# other hosts. Section 6.3 reports speedups over Herbie of up to about 2x on C and the library
# targets, which those plots show above 1.5x on every machine, and gaps of a few percent on the
# hardware targets and on Julia and Python, whose best points reach about 1.03x on three machines.
# The Julia and Python speedups are reported with no minimum, since one of the four machines shows no
# Python point in Herbie's range at all.
CLANG_MIN_SPEEDUP = 2.0
# A run may leave out benchmarks that Herbie or Chassis timed out or failed on, which the summary
# lists, but no more than this share of each side's benchmarks. The two ARM runs of the original
# case lost 5 of Herbie's 53 mathematics benchmarks and 6 of Chassis's 81 on fdlibm, and a host
# shared with other work times out more often.
MAX_FAILED_SHARE = 0.2
# The fewest benchmarks that each target's comparison with Herbie has to aggregate. The hardware
# targets cannot run Herbie's programs that call library functions, so the plots in ASPLOS25.md
# show about 20 of the 81 benchmarks for them and 60 to 70 for the other targets.
MIN_COMPARABLE = 10
# Herbie reports these statuses for a benchmark it produced no program for.
FAILED_STATUSES = ("timeout", "error", "crash")
HERBIE_MIN_SPEEDUP = {
	"arith": 1.01,
	"arith-fma": 1.01,
	"avx": 1.01,
	"c": 1.25,
	"numpy": 1.25,
	"vdt": 1.25,
	"fdlibm": 1.25,
}


def point(core: dict) -> tuple[float, float]:
	bits = {"binary32": 32, "binary64": 64, None: 64}[core["prec"]]
	time, error = core["time"], core["err"]
	if any(type(v) not in (int, float) or not math.isfinite(v) for v in (time, error)):
		raise ValueError("time and error must be finite numbers")
	if time <= 0 or not 0 <= error <= bits:
		raise ValueError("time must be positive and error must fit the output precision")
	return time, error


def rows(report: dict, names: list[str], target: str, *, improve: bool) -> list[dict]:
	if report["platform"] != target or type(report["seed"]) is not int or report["seed"] != 1:
		raise ValueError(f"{target}: wrong target or seed")
	if improve and report["time_unit"] != "ms":
		raise ValueError(f"{target}: expected measured milliseconds")
	entries = report["cores"]
	if not isinstance(entries, list) or len(entries) != len(names):
		raise ValueError(f"{target}: incomplete benchmark coverage")
	if {row["input_core"]["name"] for row in entries} != set(names):
		raise ValueError(f"{target}: missing, duplicate, or unexpected benchmark names")
	keys = set()
	for row in entries:
		input_core = row["input_core"]
		key = input_core["key"]
		if not isinstance(key, str) or not key or key in keys:
			raise ValueError(f"{target}: missing or duplicate benchmark keys")
		keys.add(key)
		if input_core["time"] is not None:
			point(input_core)
		fields = (
			("platform_cores",)
			if improve
			else ("platform_cores", "supported_cores", "desugared_cores")
		)
		for field in fields:
			cores = row[field]
			if not isinstance(cores, list):
				raise ValueError(f"{target}: {field} must be a list")
			for item in cores:
				core = item["platform_core"] if improve else item
				if core["key"] != key:
					raise ValueError(f"{target}: candidate belongs to a different benchmark")
				if field == "platform_cores" or core["time"] is not None:
					point(core)
	return entries


def frontiers(groups: list[list[dict]]) -> list[list[tuple[float, float]]]:
	# Use the same convex Pareto aggregation as the artifact's Figures 7-9.
	if platform.machine() in {"arm64", "aarch64"}:
		os.environ["NO_AVX"] = "1"
	sys.path.insert(0, str(Path("infra/platforms").resolve()))
	from platforms.fpcore import FPCore
	from platforms.shim import shim_pareto

	return shim_pareto(
		*[[FPCore.from_json(core) for core in group] for group in groups], use_time=True
	)


def best_speedup(
	candidates: list[tuple[float, float]], baselines: list[tuple[float, float]]
) -> float:
	if not candidates or not baselines:
		raise ValueError("no measured aggregate frontier")
	if any(
		not math.isfinite(t) or not math.isfinite(e) or t <= 0 or e < 0
		for t, e in candidates + baselines
	):
		raise ValueError("invalid aggregate frontier")
	# Remove dominated baselines, so beating an unnecessarily slow Clang flag cannot pass.
	baseline_frontier = []
	best_error = math.inf
	for time, error in sorted(baselines):
		if error < best_error:
			baseline_frontier.append((time, error))
			best_error = error
	return max(
		(
			time / min(t for t, e in candidates if e <= error + 1e-9)
			if any(e <= error + 1e-9 for _, e in candidates)
			else 0.0
		)
		for time, error in baseline_frontier
	)


def evaluate(reference: dict, output: Path, targets: set[str], revision: str) -> dict:
	comparisons = {target: [[], [], []] for target in targets}
	clang_cores = []
	clang_count = 0
	clang_baselines = {flags: [0.0, 0.0] for flags in CLANG_FLAGS}
	coverage = {target: 0 for target in targets}
	measured_counts = {target: 0 for target in targets}
	chassis_failures = {target: [] for target in targets}
	avx_crashes = []
	baseline_failures = {}
	for suite, names in reference.items():
		baseline = json.loads(
			(output.parent / "baseline" / f"{suite}-1" / "baseline.json").read_text()
		)
		if (
			baseline["seed"] != "1"
			or type(baseline["iterations"]) is not int
			or baseline["iterations"] <= 0
		):
			raise ValueError(f"{suite}: stale or unoptimized Herbie baseline")
		baseline_tests = baseline["tests"]
		if len(baseline_tests) != len(names) or {test["name"] for test in baseline_tests} != set(
			names
		):
			raise ValueError(f"{suite}: incomplete Herbie baseline coverage")
		baseline_failures[suite] = {
			test["name"]: test["status"]
			for test in baseline_tests
			if test["status"] in FAILED_STATUSES
		}
		report = json.loads((output / f"{suite}-1" / "results.json").read_text())
		if set(report) != targets:
			raise ValueError(f"{suite}: wrong target coverage")
		for target in sorted(targets):
			# merge.py builds results.json from each target's reports, so the two must agree.
			target_dir = output / f"{suite}-1" / target
			for field, path in (
				(report[target]["improve"], target_dir / "improve.json"),
				(report[target]["compare"]["baseline"], target_dir / "cross-compile-baseline.json"),
			):
				if field != json.loads(path.read_text()):
					raise ValueError(f"{suite}/{target}: results.json differs from {path.name}")
			improve = report[target]["improve"]
			improved = rows(improve, names, target, improve=True)
			compared = rows(report[target]["compare"]["baseline"], names, target, improve=False)
			measured_rows = [row for row in improved if row["input_core"]["time"] is not None]
			measured_counts[target] += len(measured_rows)
			raw_path = output / f"{suite}-1" / target / "herbie.json"
			if not raw_path.exists():
				# improve.py ends the AVX search without a report when Herbie crashes on it with seed
				# 1, and the evaluation goes on with no AVX programs for the suite.
				if target == "avx" and not any(row["platform_cores"] for row in improved):
					avx_crashes.append(suite)
					continue
				raise ValueError(
					f"{suite}/{target}: {raw_path} is missing, so the search never ended"
				)
			raw = json.loads(raw_path.read_text())
			if (
				raw["commit"] != revision
				or raw["seed"] != "1"
				or type(raw["iterations"]) is not int
				or raw["iterations"] <= 0
			):
				raise ValueError(f"{suite}/{target}: stale or unoptimized Chassis report")
			raw_names = [test["name"] for test in raw["tests"]]
			measured_names = {row["input_core"]["name"] for row in measured_rows}
			if len(raw_names) != len(set(raw_names)) or set(raw_names) != measured_names:
				raise ValueError(f"{suite}/{target}: raw and measured benchmark coverage differ")
			raw_status = {test["name"]: test.get("status") for test in raw["tests"]}
			for row in measured_rows:
				if not row["platform_cores"]:
					# A timeout or an error leaves no program, and so does a program whose driver
					# failed to run, which improve.py drops.
					name = row["input_core"]["name"]
					status = raw_status[name]
					reason = status if status in FAILED_STATUSES else "no timed program"
					chassis_failures[target].append(f"{suite}: {name} ({reason})")
			for row in compared:
				platform_cores = row["platform_cores"]
				supported = [
					core
					for core in row["supported_cores"]
					if core["time"] is not None and core["err"] is not None
				]
				desugared = [
					core
					for core in row["desugared_cores"]
					if core["time"] is not None and core["err"] is not None
				]
				# Match the supported benchmark intersection used by Figure 9.
				if platform_cores and supported and desugared:
					comparisons[target][0].extend(platform_cores)
					comparisons[target][1].extend(supported)
					comparisons[target][2].extend(desugared)
					coverage[target] += 1
			if target == "c":
				measured = [row for row in improved if row["input_core"]["time"] is not None]
				configs = improve["extra"]
				if len(configs) != 12 or {tuple(flags) for flags, _, _ in configs} != CLANG_FLAGS:
					raise ValueError(f"{suite}: expected all 12 Clang configurations")
				if not measured:
					raise ValueError(f"{suite}: no measured C benchmarks")
				for row in measured:
					clang_count += bool(row["platform_cores"])
					clang_cores.extend(core["platform_core"] for core in row["platform_cores"])
				for flags, times, errors in configs:
					if len(times) != len(measured) or len(errors) != len(measured):
						raise ValueError(f"{suite}: incomplete Clang measurements")
					for row, time, error in zip(measured, times, errors):
						t, e = point(dict(row["input_core"], time=time, err=error))
						# Both sides must cover the same benchmarks when a Chassis search times out.
						if row["platform_cores"]:
							clang_baselines[tuple(flags)][0] += t
							clang_baselines[tuple(flags)][1] += e
	excluded = {}
	if avx_crashes:
		excluded["avx"] = f"the AVX search crashed with seed 1 on {', '.join(avx_crashes)}"
	benchmarks = sum(map(len, reference.values()))
	problems = []
	failed_baseline = sum(map(len, baseline_failures.values()))
	if failed_baseline > MAX_FAILED_SHARE * benchmarks:
		problems.append(
			f"Herbie 2.0.2 timed out or failed on {failed_baseline} of {benchmarks} benchmarks"
		)
	for target in sorted(set(targets) - set(excluded)):
		failed = len(chassis_failures[target])
		if failed > MAX_FAILED_SHARE * measured_counts[target]:
			problems.append(
				f"{target}: Chassis left {failed} of {measured_counts[target]} measured "
				"benchmarks without a program"
			)
		if coverage[target] < MIN_COMPARABLE:
			problems.append(
				f"{target}: only {coverage[target]} benchmarks have Chassis and Herbie programs, "
				f"fewer than {MIN_COMPARABLE}"
			)
	if problems:
		raise ValueError(
			"too few benchmarks to compare, "
			+ "; ".join(problems)
			+ ", "
			+ json.dumps(
				{
					"comparable_benchmarks": coverage,
					"chassis_failures": chassis_failures,
					"baseline_failures": baseline_failures,
					"excluded_targets": excluded,
				}
			)
		)
	# One call starts one Chassis server for every frontier, which takes a while to load.
	compared_targets = sorted(set(comparisons) - set(excluded))
	groups = [group for target in compared_targets for group in comparisons[target]]
	*target_frontiers, clang_frontier = frontiers([*groups, clang_cores])
	results = {}
	for index, target in enumerate(compared_targets):
		chassis, supported, desugared = target_frontiers[3 * index : 3 * index + 3]
		results[target] = best_speedup(chassis, supported + desugared)
	clang_speedup = best_speedup(clang_frontier, [tuple(p) for p in clang_baselines.values()])
	summary = {
		"benchmarks": benchmarks,
		"targets": sorted(targets),
		"comparable_benchmarks": coverage,
		"excluded_targets": excluded,
		"chassis_failures": chassis_failures,
		"baseline_failures": baseline_failures,
		"herbie_aggregate_speedup": results,
		"clang_aggregate_speedup": clang_speedup,
		"clang_benchmarks": clang_count,
		"clang_minimum_speedup": CLANG_MIN_SPEEDUP,
		"herbie_minimum_speedup": {
			target: HERBIE_MIN_SPEEDUP[target] for target in results if target in HERBIE_MIN_SPEEDUP
		},
	}
	short = [
		f"{target} {speedup:.3f}x over Herbie, below {HERBIE_MIN_SPEEDUP[target]}x"
		for target, speedup in sorted(results.items())
		if speedup < HERBIE_MIN_SPEEDUP.get(target, 0.0)
	]
	if clang_speedup < CLANG_MIN_SPEEDUP:
		short.append(f"{clang_speedup:.3f}x over Clang, below {CLANG_MIN_SPEEDUP}x")
	if short:
		raise ValueError(
			"the paper's speedups are not reproduced, "
			+ "; ".join(short)
			+ ", "
			+ json.dumps(summary)
		)
	return summary


if __name__ == "__main__":
	try:
		config = json.loads(sys.argv[1])
		targets = set(config["targets"])
		if platform.machine() in {"arm64", "aarch64"}:
			targets.discard("avx")
		result = evaluate(
			config["reference"],
			Path("reports/platforms/output"),
			targets,
			config["source_revision"],
		)
		print(json.dumps(result, sort_keys=True))
	except (
		OSError,
		RuntimeError,
		ValueError,
		KeyError,
		TypeError,
		OverflowError,
		IndexError,
	) as exc:
		print(f"invalid Chassis evaluation: {exc}", file=sys.stderr)
		sys.exit(1)
