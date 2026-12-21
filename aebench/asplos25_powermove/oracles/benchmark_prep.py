from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check

from .consts import WORKLOADS
from .interpreter import experiment_python

# Builds the CZ stages of each scoped circuit the way its test script does. QAOA reads the released
# gate list, QSim builds and transpiles the released Pauli strings, and QFT, VQE and BV transpile
# the released QASM file. Each argument is a workload, its qubit count and its input.
_BUILD_SCRIPT = """\
import ast, sys
from qiskit import QuantumCircuit, transpile
from Construct_Circuit import QsimRandBenchmark, get_cz_blocks
args = sys.argv[1:]
for name, qubits, path in zip(args[0::3], args[1::3], args[2::3]):
	if name.startswith("qaoa_"):
		with open(path) as fid:
			blocks = [ast.literal_eval(fid.read())]
	elif name.startswith("qsim_"):
		blocks = get_cz_blocks(QsimRandBenchmark(int(qubits), 10, 0.3, 0).circ)
	else:
		circuit = QuantumCircuit.from_qasm_file(path)
		basis = ["u1", "u2", "u3", "cz", "id"]
		blocks = get_cz_blocks(transpile(circuit, basis_gates=basis, optimization_level=2))
	gates = sum(len(block) for block in blocks)
	if gates == 0:
		raise SystemExit(f"{name}: {path} has no CZ gates")
	print(f"{name}: {gates} CZ gates in {len(blocks)} blocks")
print(f"built {len(args) // 3} circuits")
"""


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check that builds the five scoped circuits from the released inputs.

		The inputs ship in the checkout, so only the build with qiskit, in the python3 that
		interpreter.py finds, needs the environment the agent installed.
		"""
		args = [
			str(value)
			for workload, (_, qubits, path) in WORKLOADS.items()
			for value in (workload, qubits, path)
		]
		return (
			tool_command_check(
				name="scoped_circuits_build",
				finder=experiment_python(self.runtime_path()),
				cmd=("python3", "-B", "-c", _BUILD_SCRIPT, *args),
				cwd=self.runtime_path(),
				timeout_seconds=300.0,
				signature=f"built {len(WORKLOADS)} circuits",
			),
		)
