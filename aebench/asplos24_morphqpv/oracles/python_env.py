from __future__ import annotations

from evaluator.oracles.oracle_checks_runtime import RuntimePath
from evaluator.oracles.tool_lookup import ToolFinder, python_probe

PYTHON_MIN_VERSION = (3, 9, 0)

REQUIRED_MODULES = (
	"qiskit",
	"qiskit_aer",
	"qiskit_ibm_runtime",
	"pennylane",
	"qiskit_experiments",
	"qiskit_ibm_experiment",
	"autoray",
	"qiskit_optimization",
	"qiskit_finance",
	"qiskit_nature",
	"qiskit_dynamics",
	"cv2",
)


def morphqpv_python(workspace: RuntimePath) -> ToolFinder:
	"""Find Python with the artifact's dependencies in Conda or a virtual environment."""
	return ToolFinder(
		"python3",
		workspace=workspace,
		extra_patterns=("~/.conda/envs/*/bin",),
		probe=python_probe(REQUIRED_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
	)
