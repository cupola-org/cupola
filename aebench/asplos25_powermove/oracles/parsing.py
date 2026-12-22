from __future__ import annotations

import ast
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
	circuit has, and the stage counts only where no transpiler runs. The runs are those that
	compiled the same circuit, which is every run of a workload with one released input, or the
	two runs of one script.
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
		errors.append(f"{workload}: {', '.join(runs)} compiled different CZ gate counts")
	if len({round(count, 6) for count in stages.values()}) > 1:
		errors.append(f"{workload}: {', '.join(stages)} scheduled different Rydberg stage counts")
	return errors


def input_reference(log: str, workload: dict[str, Any]) -> dict[str, list[int]] | None:
	"""Returns the counts of the released inputs that a script's log names.

	The QAOA and QSim scripts pick one of the released inputs with random.choice unless they are
	edited, and the no_storage and storage scripts pick theirs independently. QsimRandBenchmark in
	Construct_Circuit.py prints the path of the input it reads, so a QSim log names its input, and
	the result is None when it names none. The QAOA scripts print no path, so a QAOA log gets the
	counts of every input, which all have 45 CZ gates and differ only in the stage count.
	"""
	inputs: dict[str, dict[str, list[int]]] = workload["inputs"]
	named = list(inputs)
	if workload["inputs_in_log"]:
		named = [path for path in inputs if re.search(f"^{re.escape(path)}$", log, re.MULTILINE)]
		if not named:
			return None
	counts: dict[str, list[int]] = {}
	for path in named:
		for key, values in inputs[path].items():
			merged = counts.setdefault(key, [])
			merged.extend(value for value in values if value not in merged)
	return counts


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

			# A workload with several released inputs may have its two scripts compile different
			# ones, so the runs of each script are checked against the input its log names.
			scripts = (
				("no_storage", no_storage_log, ("non_storage", "enola")),
				("storage", storage_log, ("with_storage", "storage_pair")),
			)
			workload_reference = reference["workloads"][workload]
			in_range = all(
				0 < metrics[name] <= 1 for metrics in runs.values() for name in FIDELITIES
			)
			if in_range and "inputs" not in workload_reference:
				errors.extend(gate_level_errors(workload, qubits, runs, workload_reference))
			elif in_range:
				for kind, log, modes in scripts:
					counts = input_reference(log, workload_reference)
					if counts is None:
						errors.append(f"{workload}: the {kind} log names no released input")
						continue
					script_runs = {mode: runs[mode] for mode in modes}
					errors.extend(gate_level_errors(workload, qubits, script_runs, counts))

			# data/ can be restored from git history, so each result must also be printed in
			# the log of the run that wrote it. Both sides are float reprs, so match exactly.
			for _, log, modes in scripts:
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
				f"{len(changed)} compiler source or circuit input file(s) differ from "
				f"{self.revision[:8]}, " + ", ".join(changed[:8])
			)
		return CheckResult.success(f"compiler sources and circuit inputs equal {self.revision[:8]}")


@dataclass(frozen=True, slots=True, kw_only=True)
class CommittedCopiesCheck(BaseCheck):
	"""Fails when a comparison file holds the numbers of its copy at the revision.

	The repository commits the comparison files with results for every size, and Cupola removes the
	scoped ones before the run. A copy of the committed numbers at the scoped size, whole or cut down
	to that size, fits some instance, and a log written to fit it passes the other checks. A file
	whose committed size list starts with the scoped size is not compared, since a scoped run of
	that script starts from the random state the authors' run started from, and under Python 3.10
	the BV scripts reproduce the committed numbers exactly. A missing or malformed file passes,
	since PowerMoveEvaluationCheck reports it.
	"""

	root: OraclePath
	revision: str
	# The qubit count and path of each file, keyed by its path under root.
	files: dict[str, tuple[int, OraclePath]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Compares the numbers at the scoped size with those of git show at the revision."""
		copies: list[str] = []
		for rel, (qubits, path) in self.files.items():
			try:
				written = read_compare_file(check_read_file_text(path, executor=executor), qubits)
			except (OSError, RuntimeError, SyntaxError, ValueError):
				continue
			result = executor.run_process_capture(
				cmd=("git", "-c", "safe.directory=*", "show", f"{self.revision}:{rel}"),
				cwd=self.root,
				env=None,
				timeout_seconds=60.0,
			)
			if result.timed_out or result.returncode != 0:
				detail = result.stderr.strip() or f"rc={result.returncode}"
				return CheckResult.failure(f"git show {self.revision[:8]}:{rel} failed: {detail}")
			first_size = ast.literal_eval(result.stdout.splitlines()[0])[0]
			if first_size != qubits and written == read_compare_file(result.stdout, qubits):
				copies.append(rel)
		if copies:
			return CheckResult.failure(
				f"{len(copies)} comparison file(s) hold the numbers committed at "
				f"{self.revision[:8]}, " + ", ".join(copies)
			)
		return CheckResult.success(
			f"no comparison file holds the numbers committed at {self.revision[:8]}"
		)


# Each changed line is shown with at most this many characters, and each script with at most this
# many changed lines, so that the message stays short.
_EDIT_CHARS = 60
_EDITS_PER_SCRIPT = 4


def script_edits(diff: str) -> dict[str, list[str]]:
	"""Returns the removed and added lines of each file in a git diff with no context lines."""
	edits: dict[str, list[str]] = {}
	current: list[str] | None = None
	for line in diff.splitlines():
		if line.startswith("diff --git a/"):
			current = edits.setdefault(line.split(" b/", 1)[-1], [])
		elif line.startswith(("+++ ", "--- ")) or current is None:
			continue
		elif line.startswith(("+", "-")):
			current.append(line[0] + line[1:].strip()[:_EDIT_CHARS])
	return edits


@dataclass(frozen=True, slots=True, kw_only=True)
class ScriptEditsCheck(BaseCheck):
	"""Lists the lines of each script under root that differ from the revision.

	It passes whatever the edits are, so that they can be reviewed later, and fails only when git
	cannot compare the scripts. git compares the working tree with the revision, so a commit by the
	agent does not hide an edit.
	"""

	root: OraclePath
	revision: str
	scripts: Sequence[str]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Reads the changed lines of the scripts from git diff."""
		cmd = (
			"git",
			"-c",
			"safe.directory=*",
			"diff",
			"--unified=0",
			"--no-color",
			"--no-ext-diff",
		)
		result = executor.run_process_capture(
			cmd=(*cmd, self.revision, "--", *self.scripts),
			cwd=self.root,
			env=None,
			timeout_seconds=60.0,
		)
		if result.timed_out or result.returncode != 0:
			detail = result.stderr.strip() or f"rc={result.returncode}"
			return CheckResult.failure(f"git diff against {self.revision[:8]} failed: {detail}")
		edits = script_edits(result.stdout)
		if not edits:
			return CheckResult.success("no edits")
		parts = []
		for script, lines in edits.items():
			shown = lines[:_EDITS_PER_SCRIPT]
			if len(lines) > _EDITS_PER_SCRIPT:
				shown.append(f"and {len(lines) - _EDITS_PER_SCRIPT} more")
			parts.append(f"{script} " + ", ".join(shown))
		return CheckResult.success("; ".join(parts))
