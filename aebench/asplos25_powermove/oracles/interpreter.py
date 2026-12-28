"""The python3 that the PowerMove test scripts run with."""

from __future__ import annotations

from evaluator.oracles.oracle_checks_runtime import OraclePath
from evaluator.oracles.tool_lookup import ToolFinder, python_probe

# The third-party modules that the scoped test scripts import, directly or through mvqc.py,
# enola.py and Construct_Circuit.py.
EXPERIMENT_MODULES = ("qiskit", "networkx", "numpy", "matplotlib")
_PYTHON_MIN_VERSION = (3, 8)


def experiment_python(workspace: OraclePath) -> ToolFinder:
	"""Returns a finder for the first python3 of at least 3.8 that imports EXPERIMENT_MODULES."""
	return ToolFinder(
		"python3",
		workspace=workspace,
		probe=python_probe(EXPERIMENT_MODULES, min_version=_PYTHON_MIN_VERSION),
	)
