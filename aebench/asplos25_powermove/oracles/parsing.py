from __future__ import annotations

import ast
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

# Order of the nine per-compiler lists in data/<family>_{no_storage,storage}_compare.txt.
# The no_storage file holds PowerMove without storage, then Enola; the storage file holds
# PowerMove with storage, then without. Each file starts with the list of qubit counts.
METRICS = (
	"transfer_duration",
	"move_duration",
	"fidelity",
	"one_qubit_fidelity",
	"two_qubit_fidelity",
	"excitation_fidelity",
	"transfer_fidelity",
	"coherence_fidelity",
	"movement_stages",
)
FIDELITIES = METRICS[3:8]

# mvqc.py and enola.py multiply the two-qubit fidelity by FIDELITY_2Q_GATE for each CZ gate and
# the excitation fidelity by FIDELITY_IDLE for each qubit idle in each Rydberg stage, so the
# excitation fidelity without storage is FIDELITY_IDLE ** (qubits * stages - 2 * gates).
FIDELITY_2Q_GATE = 0.995
FIDELITY_IDLE = 1 - (1 - FIDELITY_2Q_GATE) / 2
# Both sides are products of the same factors, so they differ only by rounding.
GATE_LEVEL_REL_TOL = 1e-9


def gate_level_errors(
	workload: str, qubits: int, runs: dict[str, dict[str, float]], reference: dict[str, list[int]]
) -> list[str]:
	"""Returns why the gate-level fidelities do not fit the workload's circuit, if they do not.

	placer.py seeds the global RNG once at import, so durations, movement stages, transfer and
	coherence depend on what a script compiled before. The gate-level fidelities depend only on
	the CZ gates and the Rydberg stages, which come from the circuit and, for the QASM and QSim
	circuits, from the transpiler of the installed qiskit. The reference lists the CZ counts the
	circuit has, and the stage count only where no transpiler runs.
	"""
	errors: list[str] = []
	cz_gates: set[int] = set()
	stages: dict[str, float] = {}
	for mode, metrics in runs.items():
		label = f"{workload}.{mode}"
		if not math.isclose(metrics["one_qubit_fidelity"], 1.0, rel_tol=GATE_LEVEL_REL_TOL):
			errors.append(f"{label}: one-qubit fidelity {metrics['one_qubit_fidelity']:.6g}, not 1")
		two_qubit = metrics["two_qubit_fidelity"]
		gates = [
			n
			for n in reference["cz_gates"]
			if math.isclose(two_qubit, FIDELITY_2Q_GATE**n, rel_tol=GATE_LEVEL_REL_TOL)
		]
		if not gates:
			errors.append(
				f"{label}: two-qubit fidelity {two_qubit:.6g} does not match the "
				f"{' or '.join(map(str, reference['cz_gates']))} CZ gates of the circuit"
			)
			continue
		cz_gates.add(gates[0])
		excitation = metrics["excitation_fidelity"]
		if mode == "with_storage":
			if not math.isclose(excitation, 1.0, rel_tol=GATE_LEVEL_REL_TOL):
				errors.append(f"{label}: storage did not eliminate excitation error")
			continue
		count = (math.log(excitation) / math.log(FIDELITY_IDLE) + 2 * gates[0]) / qubits
		stages[mode] = count
		if round(count) < 1 or not math.isclose(count, round(count), abs_tol=1e-6):
			errors.append(
				f"{label}: excitation fidelity {excitation:.6g} fits no whole number of Rydberg "
				f"stages for {gates[0]} CZ gates on {qubits} qubits"
			)
		elif "stages" in reference and round(count) not in reference["stages"]:
			errors.append(
				f"{label}: excitation fidelity {excitation:.6g} gives {round(count)} Rydberg "
				f"stages, expected {' or '.join(map(str, reference['stages']))}"
			)
	if len(cz_gates) > 1:
		errors.append(f"{workload}: the three runs compiled different CZ gate counts")
	if len({round(count, 6) for count in stages.values()}) > 1:
		errors.append(f"{workload}: PowerMove and Enola scheduled different Rydberg stage counts")
	return errors


PRINTED_FIDELITY = re.compile(
	r"^cir_fidelity_(?:1q_gate|2q_gate|2q_gate_for_idle|atom_transfer|coherence) (\S+)$",
	re.MULTILINE,
)


def read_compare_file(text: str, qubits: int) -> tuple[dict[str, float], dict[str, float]]:
	"""Returns both compilers' metrics at the given size from one comparison file."""
	rows = [ast.literal_eval(line) for line in text.splitlines() if line.strip()]
	if len(rows) != 1 + 2 * len(METRICS):
		raise ValueError(f"expected {1 + 2 * len(METRICS)} lines, found {len(rows)}")
	if qubits not in rows[0]:
		raise ValueError(f"no results for {qubits} qubits")
	col = rows[0].index(qubits)
	values = [float(row[col]) for row in rows[1:]]
	n = len(METRICS)
	return dict(zip(METRICS, values[:n])), dict(zip(METRICS, values[n:]))


def execution_time(metrics: dict[str, float]) -> float:
	"""Returns the transfer and movement time of a compiled circuit in microseconds."""
	return metrics["transfer_duration"] + metrics["move_duration"]


def claim_errors(workload: str, runs: dict[str, dict[str, float]]) -> list[str]:
	"""Returns the paper's claims that the workload's results do not show.

	PowerMove without storage beats Enola in fidelity and execution time on every Table 3 row.
	Each storage script compiles PowerMove with storage and without it, and storage raises
	fidelity on every scoped circuit but VQE, where the extra inter-zone movement costs more.
	"""
	errors: list[str] = []
	pm, enola = runs["non_storage"], runs["enola"]
	if pm["fidelity"] <= enola["fidelity"]:
		errors.append(
			f"{workload}: PowerMove fidelity {pm['fidelity']:.4g} is not above Enola's "
			f"{enola['fidelity']:.4g}"
		)
	if execution_time(pm) >= execution_time(enola):
		errors.append(
			f"{workload}: PowerMove execution time {execution_time(pm):.6g} us is not below "
			f"Enola's {execution_time(enola):.6g} us"
		)
	stored, plain = runs["with_storage"]["fidelity"], runs["storage_pair"]["fidelity"]
	if workload == "vqe_30" and stored >= plain:
		errors.append(
			f"vqe_30: fidelity with storage {stored:.4g} is not below {plain:.4g} without it, "
			"the paper's tradeoff"
		)
	elif workload != "vqe_30" and stored <= plain:
		errors.append(
			f"{workload}: fidelity with storage {stored:.4g} is not above {plain:.4g} without it"
		)
	return errors


@dataclass(frozen=True, slots=True, kw_only=True)
class PowerMoveEvaluationCheck(BaseCheck):
	# workload -> (qubits, no_storage data, storage data, no_storage log, storage log)
	workloads: dict[str, tuple[int, OraclePath, OraclePath, OraclePath, OraclePath]]
	reference_path: Path

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		reference = json.loads(self.reference_path.read_text(encoding="utf-8"))

		results: dict[str, dict[str, dict[str, float]]] = {}
		errors: list[str] = []
		for workload, (qubits, *paths) in self.workloads.items():
			try:
				no_storage_txt, storage_txt, no_storage_log, storage_log = (
					check_read_file_text(path, executor=executor) for path in paths
				)
				pm, enola = read_compare_file(no_storage_txt, qubits)
				pm_storage, pm_pair = read_compare_file(storage_txt, qubits)
			except (OSError, RuntimeError, SyntaxError, ValueError) as exc:
				errors.append(f"{workload}: {exc}")
				continue
			runs = {
				"non_storage": pm,
				"enola": enola,
				"with_storage": pm_storage,
				"storage_pair": pm_pair,
			}
			results[workload] = runs

			for mode, metrics in runs.items():
				if not all(0 < metrics[name] <= 1 for name in FIDELITIES):
					errors.append(f"{workload}.{mode}: fidelity outside (0, 1]")
				elif not math.isclose(
					metrics["fidelity"],
					math.prod(metrics[name] for name in FIDELITIES),
					rel_tol=1e-8,
				):
					errors.append(
						f"{workload}.{mode}: total fidelity is not the product of its components"
					)

			if all(0 < metrics[name] <= 1 for metrics in runs.values() for name in FIDELITIES):
				errors.extend(
					gate_level_errors(workload, qubits, runs, reference["workloads"][workload])
				)

			# data/ can be restored from git history, so each result must also be printed in
			# the log of the run that wrote it. Both sides are float reprs, so match exactly.
			for log, modes in (
				(no_storage_log, ("non_storage", "enola")),
				(storage_log, ("with_storage", "storage_pair")),
			):
				if "Traceback (most recent call last):" in log:
					errors.append(f"{workload}: log has a Python traceback")
				printed = [float(value) for value in PRINTED_FIDELITY.findall(log)]
				logged = {tuple(printed[i : i + 5]) for i in range(0, len(printed), 5)}
				for mode in modes:
					if tuple(runs[mode][name] for name in FIDELITIES) not in logged:
						errors.append(f"{workload}.{mode}: fidelities not found in the log")

		if errors:
			return CheckResult.failure("invalid PowerMove results: " + "; ".join(errors))

		for workload, runs in results.items():
			errors.extend(claim_errors(workload, runs))

		if errors:
			return CheckResult.failure("PowerMove claim mismatch: " + "; ".join(errors))
		return CheckResult.success("all five workloads fit their circuits and the paper's claims")


@dataclass(frozen=True, slots=True, kw_only=True)
class SourcesUnchangedCheck(BaseCheck):
	"""Requires the files that match pathspecs under root to equal their state at revision.

	git compares the working tree with the revision, so a commit by the agent does not hide an
	edit, and safe.directory lets it read a checkout that another user owns.
	"""

	root: OraclePath
	revision: str
	pathspecs: Sequence[str]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Lists the files that differ from the revision with git diff."""
		cmd = ("git", "-c", "safe.directory=*", "diff", "--name-only", self.revision, "--")
		result = executor.run_process_capture(
			cmd=(*cmd, *self.pathspecs),
			cwd=self.root,
			env=None,
			timeout_seconds=60.0,
		)
		if result.timed_out or result.returncode != 0:
			detail = result.stderr.strip() or f"rc={result.returncode}"
			return CheckResult.failure(f"git diff against {self.revision[:8]} failed: {detail}")
		changed = result.stdout.splitlines()
		if changed:
			return CheckResult.failure(
				f"{len(changed)} compiler source file(s) differ from {self.revision[:8]}, "
				+ ", ".join(changed[:8])
			)
		return CheckResult.success(f"compiler sources equal {self.revision[:8]}")
