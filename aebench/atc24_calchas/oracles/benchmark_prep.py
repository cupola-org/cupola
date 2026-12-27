from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check

from .interpreter import experiment_python
from .parsing import DatasetManifestCheck

# Loads each dataset the way the experiment scripts do, and requires a 0 or 1 label in the last
# column with at least one failure.
_LOAD_SCRIPT = """\
import sys
import numpy as np
for path in sys.argv[1:]:
	data = np.loadtxt(path, delimiter=",", skiprows=1, dtype="str").astype("float")
	if data.ndim != 2 or len(data) < 2:
		sys.exit(f"{path}: expected a header and rows of features")
	labels = set(data[:, -1].tolist())
	if not labels <= {0.0, 1.0} or 1.0 not in labels:
		sys.exit(f"{path}: the last column must hold 0 or 1 labels with at least one 1")
	print(f"{path}: {len(data)} rows, {int(data[:, -1].sum())} failures")
print(f"loaded {len(sys.argv) - 1} datasets")
"""
_LOAD_TIMEOUT_SECONDS = 300.0


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Validate the four released prediction datasets."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check of each dataset's header and first row, and one that loads them all.

		The datasets ship in the checkout, so only the load with numpy, in the python3 that
		interpreter.py finds, needs the environment the agent installed.
		"""
		manifest = json.loads(self.ref_path("datasets.ref.json").read_text(encoding="utf-8"))
		files = tuple(manifest["files"])
		return (
			DatasetManifestCheck(
				name="released_dataset_manifest",
				root=self.runtime_path(),
				files=files,
			),
			tool_command_check(
				name="released_datasets_load",
				finder=experiment_python(self.runtime_path()),
				cmd=("python3", "-B", "-c", _LOAD_SCRIPT, *files),
				timeout_seconds=_LOAD_TIMEOUT_SECONDS,
				signature=f"loaded {len(files)} datasets",
			),
		)
