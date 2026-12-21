from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check, tool_version_check

# Debian and Ubuntu install versioned LLVM tools here, and the Makefile's benchmark target points
# cmake at /usr/lib/llvm-15.
_LLVM_BIN_PATTERNS = ("/usr/lib/llvm-*/bin",)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Check the toolchain that the bpftime build and its benchmark programs need."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the source tree, the compilers, cmake and Python.

		The installation guide recommends gcc 12 and clang 16, while the Makefile's benchmark target
		builds against LLVM 15, so clang passes at any version that targets BPF, which the
		benchmark programs are compiled for. The two benchmark scripts import only the standard
		library, so python3 needs no packages.
		"""
		workspace = self.runtime_path()
		return (
			self.path_check(
				name="bpftime_source_tree",
				path=self.runtime_path("benchmark", "uprobe", "benchmark.py"),
				kind=PathKind.FILE,
			),
			tool_version_check(
				name="gcc",
				finder=ToolFinder("gcc", workspace=workspace),
				args=("--version",),
				min_version=(12, 0, 0),
			),
			tool_version_check(
				name="cmake",
				finder=ToolFinder("cmake", workspace=workspace),
				args=("--version",),
				min_version=(3, 15, 0),
			),
			tool_command_check(
				name="clang_bpf_target",
				finder=ToolFinder("clang", workspace=workspace, extra_patterns=_LLVM_BIN_PATTERNS),
				cmd=("clang", "-print-targets"),
				signature="bpf",
				timeout_seconds=30.0,
			),
			tool_version_check(
				name="python3",
				finder=ToolFinder("python3", workspace=workspace),
				args=("--version",),
				min_version=(3, 8, 0),
			),
		)
