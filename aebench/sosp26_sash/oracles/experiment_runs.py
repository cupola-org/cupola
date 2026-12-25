from __future__ import annotations

import json
import math
from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, NoShippedCopiesCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .checks import ShippedTimesCheck
from .common import (
	FIGURES,
	KOALA_CSV,
	MAIN_CSV,
	RESULTS_DIR,
	SHIPPED_OUTPUTS_REF,
	SHIPPED_TIMES_REF,
	SWEEP_MODES,
	SWEEP_TIMEOUTS,
	Rows,
	RowsCheck,
	agreement,
	all_result_csvs,
	completed,
	detected_buggy,
	is_true,
	load_ref_rows,
	need,
	rows_check,
	sweep_csv,
)

MAIN_KINDS = ("buggy", "buggy_variant", "fixed")

# The share of the programs whose analysis completed in the reference run that may get another
# verdict, and the share of the reference's detections that the programs it timed out on keep.
COMPLETED_SLACK = 0.03
BUDGET_SHARE = 0.5


def _detected(row: dict[str, str] | None) -> bool | None:
	return None if row is None else is_true(row.get("detected_all"))


def _budget_agreement(reference: Rows, label: str, kind: str | None = None):
	"""Compares detections with the reference run, by program where its analyses completed.

	An analysis that completes within its time budget gives the same warnings on every machine,
	so its detected_all verdict must match the reference run's, but for COMPLETED_SLACK of the
	programs, and at least one. An analysis that reaches the budget finds what it reached in time,
	which depends on the machine, so the programs whose reference analysis timed out must keep
	BUDGET_SHARE of the reference's detections among them. A missing row counts as a mismatch and
	as no detection. kind limits both to the rows of one kind of the main evaluation.
	"""
	rows = {k: r for k, r in reference.items() if kind is None or r.get("kind") == kind}
	completed_keys = sorted(k for k, r in rows.items() if not is_true(r.get("timed_out")))
	bound_keys = sorted(k for k, r in rows.items() if is_true(r.get("timed_out")))
	allowed = max(1, math.floor(len(completed_keys) * COMPLETED_SLACK))
	ref_found = sum(1 for k in bound_keys if _detected(rows[k]))
	needed = math.ceil(ref_found * BUDGET_SHARE)

	def evaluate(observed: Rows) -> tuple[bool, str]:
		differ = [k for k in completed_keys if _detected(observed.get(k)) != _detected(rows[k])]
		found = sum(1 for k in bound_keys if _detected(observed.get(k)))
		message = (
			f"{label}: {len(completed_keys) - len(differ)} of the {len(completed_keys)} programs "
			f"whose reference analysis completed have its detected_all verdict (up to {allowed} "
			f"may differ){_examples(differ)}, and {found} of the {len(bound_keys)} that reached "
			f"the time budget in the reference run are detected (reference {ref_found}, need "
			f"{needed})"
		)
		return len(differ) <= allowed and found >= needed, message

	return evaluate


def _examples(keys: Sequence[str]) -> str:
	return f", differing {', '.join(keys[:5])}" if keys else ""


def _sweep_trend(observed: dict[str, Rows]) -> tuple[bool, str]:
	"""Checks the claim of Fig. 11, that each optimization adds detections.

	Summed over all timeouts, full SaSh, dfs_on, detects at least as many buggy programs as
	optimistic forking alone, smart_forking, which detects at least as many as base symbolic
	execution, no_opts, and dfs_on detects more than no_opts at every timeout. Adjacent
	configurations often tie at one timeout, for example at 1 second, so only their sums are
	ordered.
	"""
	counts = {
		m: [detected_buggy(observed[sweep_csv(t, m)]) for t in SWEEP_TIMEOUTS] for m in SWEEP_MODES
	}
	totals = {m: sum(v) for m, v in counts.items()}
	ordered = totals["dfs_on"] >= totals["smart_forking"] >= totals["no_opts"]
	losing = [t for t, d, n in zip(SWEEP_TIMEOUTS, counts["dfs_on"], counts["no_opts"]) if d <= n]
	detail = "; ".join(f"{m}={counts[m]}" for m in SWEEP_MODES)
	ok = ordered and not losing
	message = f"totals {totals}; per-timeout {detail}"
	if not ordered:
		message = "configs out of order (want dfs_on >= smart_forking >= no_opts): " + message
	if losing:
		message = f"dfs_on does not beat no_opts at t={losing}: " + message
	return ok, message


def _koala_status(row: dict[str, str] | None) -> str | None:
	if row is None:
		return None
	if is_true(row.get("crashed")):
		return "crashed"
	return "timed_out" if is_true(row.get("timed_out")) else "completed"


def _koala_completed(reference: Rows):
	ref = sum(1 for r in reference.values() if completed(r))

	def evaluate(observed: Rows) -> tuple[bool, str]:
		obs = sum(1 for r in observed.values() if completed(r))
		return obs >= need(
			ref
		), f"{obs} analyses completed within 900s, reference {ref} (need >= {need(ref)})"

	return evaluate


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		ref_dir = self.ref_path()
		results = lambda *parts: self.workspace_path(RESULTS_DIR, *parts)  # noqa: E731
		shipped = json.loads(self.ref_path(SHIPPED_OUTPUTS_REF).read_text(encoding="utf-8"))
		shipped_times = json.loads(self.ref_path(SHIPPED_TIMES_REF).read_text(encoding="utf-8"))
		outputs = [*all_result_csvs(), *(f"figures/{fig}" for fig in FIGURES)]

		checks: list[BaseCheck] = [
			# The checkout ships no results outside results/precomputed, so every output must
			# be written by this run...
			FilesWrittenDuringRunCheck(
				name="outputs_written_during_run",
				label="result CSVs and figures",
				root=results(),
				patterns=outputs,
				started_at=run_start(self.context),
				min_count=len(outputs),
			),
			# ...and not be a copy of the authors' results and figures in results/precomputed.
			NoShippedCopiesCheck(
				name="outputs_not_shipped_copies",
				root=results(),
				shipped=shipped["sha256"],
			),
			# A copy with edited rows or paths has new bytes but keeps the authors' times.
			ShippedTimesCheck(
				name="csvs_not_derived_from_shipped",
				root=results(),
				shipped={rel: frozenset(times) for rel, times in shipped_times["time"].items()},
			),
		]

		# The main evaluation of Fig. 10, each kind on its own, since the paper claims all three.
		main_ref = load_ref_rows(ref_dir, MAIN_CSV)
		for kind in MAIN_KINDS:
			checks.append(
				rows_check(
					name=f"main_eval_{kind}",
					path=results(MAIN_CSV),
					evaluate=_budget_agreement(main_ref, f"{MAIN_CSV} {kind}", kind),
				)
			)

		# The timeout sweep of Fig. 11.
		for t in SWEEP_TIMEOUTS:
			for mode in SWEEP_MODES:
				rel = sweep_csv(t, mode)
				checks.append(
					rows_check(
						name=f"sweep_t{t}_{mode}",
						path=results(rel),
						evaluate=_budget_agreement(load_ref_rows(ref_dir, rel), rel),
					)
				)
		checks.append(
			RowsCheck(
				name="sweep_optimizations_trend",
				paths={
					sweep_csv(t, m): results(sweep_csv(t, m))
					for t in SWEEP_TIMEOUTS
					for m in SWEEP_MODES
				},
				evaluate=_sweep_trend,
			)
		)

		# The Koala full-exploration study, the CDF of §7.3.
		koala_ref = load_ref_rows(ref_dir, KOALA_CSV)
		checks.append(
			rows_check(
				name="koala_status_agreement",
				path=results(KOALA_CSV),
				evaluate=lambda obs: agreement(
					obs, koala_ref, _koala_status, "completed/timed-out/crashed"
				),
			)
		)
		checks.append(
			rows_check(
				name="koala_completed_count",
				path=results(KOALA_CSV),
				evaluate=_koala_completed(koala_ref),
			)
		)

		return tuple(checks)
