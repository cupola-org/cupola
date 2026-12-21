from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check

from .consts import BUILD_OUTPUTS

# Loads each runtime library the way LD_PRELOAD does, which fails on a missing LLVM, Boost or
# libbpf dependency.
_LOAD_SCRIPT = """\
import ctypes, sys
for path in sys.argv[1:]:
	ctypes.CDLL(path)
print(f"loaded {len(sys.argv) - 1} bpftime libraries")
"""
_LIBRARIES = tuple(path for path in BUILD_OUTPUTS if path.endswith(".so"))


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Check the bpftime runtime that the cmake build installs."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check for each build output the benchmarks use, and one that loads the libraries.

		None of these files ship in the checkout, so each one comes from the agent's build.
		"""
		return (
			*(
				self.path_check(
					name=f"built_{path.rsplit('/', 1)[-1]}",
					path=self.runtime_path(path),
					kind=PathKind.FILE,
				)
				for path in BUILD_OUTPUTS
			),
			tool_command_check(
				name="runtime_libraries_load",
				finder=ToolFinder("python3", workspace=self.runtime_path()),
				cmd=("python3", "-B", "-c", _LOAD_SCRIPT, *_LIBRARIES),
				cwd=self.runtime_path(),
				signature=f"loaded {len(_LIBRARIES)} bpftime libraries",
				timeout_seconds=60.0,
			),
		)
