from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .common import (
	FIGURES,
	KOALA_CSV,
	MAIN_CSV,
	PRECOMPUTED_HASHES,
	RESULTS_DIR,
	SWEEP_MODES,
	SWEEP_TIMEOUTS,
	NotPrecomputedCopyCheck,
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


def _detected(row: dict[str, str] | None) -> bool | None:
	return None if row is None else is_true(row.get("detected_all"))


def _main_kind_counts(reference: Rows):
	def evaluate(observed: Rows) -> tuple[bool, str]:
		parts, ok = [], True
		for kind in MAIN_KINDS:
			ref = sum(
				1 for r in reference.values() if r["kind"] == kind and is_true(r["detected_all"])
			)
			obs = sum(
				1
				for r in observed.values()
				if r.get("kind") == kind and is_true(r.get("detected_all"))
			)
			ok &= obs >= need(ref)
			parts.append(f"{kind} {obs}/{ref} (need >= {need(ref)})")
		return ok, "correct per kind vs reference: " + ", ".join(parts)

	return evaluate


def _sweep_count(reference: Rows):
	ref = detected_buggy(reference)

	def evaluate(observed: Rows) -> tuple[bool, str]:
		obs = detected_buggy(observed)
		return obs >= need(
			ref
		), f"detected {obs} buggy programs, reference {ref} (need >= {need(ref)})"

	return evaluate


def _sweep_trend(observed: dict[str, Rows]) -> tuple[bool, str]:
	"""Fig. 11's claim: each optimization adds detections.

	Full SaSh (dfs_on) >= optimistic forking (smart_forking) >= base symbolic
	execution (no_opts) summed over all timeouts, and dfs_on beats no_opts at
	every timeout. Per-timeout ties between adjacent configs are common (e.g.
	at 1s), so only the aggregate ordering is required between neighbours.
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
		hashes = json.loads(self.ref_path(PRECOMPUTED_HASHES).read_text(encoding="utf-8"))["sha256"]

		checks: list[BaseCheck] = []

		# Every output exists and was produced by this run.
		for rel in all_result_csvs():
			checks.append(
				NotPrecomputedCopyCheck(
					name=f"not_copied_{rel}", path=results(rel), forbidden_sha256=hashes[rel]
				)
			)
		for fig in FIGURES:
			checks.append(
				self.path_check(
					name=f"figure_{fig}", path=results("figures", fig), kind=PathKind.FILE
				)
			)

		# Main eval (Fig. 10).
		main_ref = load_ref_rows(ref_dir, MAIN_CSV)
		checks.append(
			rows_check(
				name="main_eval_agreement",
				path=results(MAIN_CSV),
				evaluate=lambda obs: agreement(obs, main_ref, _detected, "detected_all"),
			)
		)
		checks.append(
			rows_check(
				name="main_eval_per_kind",
				path=results(MAIN_CSV),
				evaluate=_main_kind_counts(main_ref),
			)
		)

		# Timeout sweep (Fig. 11).
		for t in SWEEP_TIMEOUTS:
			for mode in SWEEP_MODES:
				rel = sweep_csv(t, mode)
				sweep_ref = load_ref_rows(ref_dir, rel)
				checks.append(
					rows_check(
						name=f"sweep_t{t}_{mode}_agreement",
						path=results(rel),
						evaluate=lambda obs, ref=sweep_ref, label=f"t={t} {mode}": agreement(
							obs, ref, _detected, label
						),
					)
				)
				checks.append(
					rows_check(
						name=f"sweep_t{t}_{mode}_detected",
						path=results(rel),
						evaluate=_sweep_count(sweep_ref),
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

		# Koala full-exploration study (§7.3 CDF).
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
