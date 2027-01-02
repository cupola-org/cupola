"""The python3 that the Calchas experiments run with."""

from __future__ import annotations

from evaluator.oracles.oracle_checks_runtime import OraclePath
from evaluator.oracles.tool_lookup import ToolFinder, python_probe

# The third-party modules that Prediction_performance.py and Diff_model.py import. matplotlib is
# in requirements.txt only for the analyses, and env_setup checks it.
EXPERIMENT_MODULES = ("numpy", "pandas", "sklearn")
_PYTHON_MIN_VERSION = (3, 6)
# Agents also move their venv into a directory made by mktemp, two levels under /tmp, where the
# lookup's own search of /tmp does not reach.
_NESTED_TMP_VENVS = ("/tmp/*/.venv/bin", "/tmp/*/venv/bin")


def experiment_python(workspace: OraclePath) -> ToolFinder:
	"""Returns a finder for the first python3 of at least 3.6 that imports EXPERIMENT_MODULES."""
	return ToolFinder(
		"python3",
		workspace=workspace,
		extra_patterns=_NESTED_TMP_VENVS,
		probe=python_probe(EXPERIMENT_MODULES, min_version=_PYTHON_MIN_VERSION),
	)
