from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check

from .interpreter import experiment_python

# PowerMove is pure Python with no build step, so the build is that both compilers run from the
# repository root. The script compiles one CZ gate on a 2x2 grid with PowerMove with and without
# the storage zone and with Enola, each of which returns nine finite metrics.
_COMPILE_SCRIPT = """\
import math, random
import qiskit.qasm2
from mvqc import mvqc
from enola import enola
runs = (
	lambda: mvqc([[(0, 1)]], 2, 4, True),
	lambda: mvqc([[(0, 1)]], 2, 4, False),
	lambda: enola([[(0, 1)]], 2, 4),
)
for run in runs:
	random.seed(0)
	result = run()
	if len(result) != 9 or not all(math.isfinite(value) for value in result):
		raise SystemExit(f"unexpected compiler output {result!r}")
print("PowerMove and Enola compiled the test circuit")
"""


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return (
			tool_command_check(
				name="powermove_and_enola_compile",
				finder=experiment_python(self.runtime_path()),
				cmd=("python3", "-B", "-c", _COMPILE_SCRIPT),
				cwd=self.runtime_path(),
				timeout_seconds=120.0,
				signature="PowerMove and Enola compiled the test circuit",
			),
		)
