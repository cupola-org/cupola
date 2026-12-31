from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import (
	ToolFinder,
	python_probe,
	tool_command_check,
	tool_version_check,
)

from .consts import VERUS_COMMIT, VERUS_RELEASE_DIR, VERUS_TOOLCHAIN

# count_capybarakv_lines.py imports prettytable, which setup.sh installs with apt.
_PYTHON_MODULES = ("prettytable",)

# Directories the Dafny release is often unpacked into, and the one of dotnet tool install.
_DAFNY_PATTERNS = ("~/dafny", "../dafny", "/opt/dafny", "~/.dotnet/tools")


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Check the tools that verify and count the lines of CapybaraKV and CapybaraNS."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on Rust, Verus, tokei, python3, .NET, Dafny, scons and sloccount.

		Verus must be the build of the commit that setup.sh checks out, at the place verify-ae.sh
		runs it from. capybaraNS/README.md asks for the .NET 8.0 SDK and Dafny 4.10.0, and SCons 4
		is the first release for Python 3 only.
		"""
		workspace = self.runtime_path()
		python = ToolFinder(
			"python3",
			workspace=workspace,
			probe=python_probe(_PYTHON_MODULES, min_version=(3, 10)),
		)
		imports = ", ".join((*_PYTHON_MODULES, "sys"))
		return (
			tool_version_check(
				name="cargo_version",
				finder=ToolFinder("cargo", workspace=workspace),
				args=("--version",),
				min_version=(1, 75, 0),
			),
			# verify-ae.sh runs Verus from this place only. Verus looks for rustup on PATH and
			# runs the Rust toolchain it was built with, and rustup run gives it both.
			tool_command_check(
				name="verus_version",
				finder=ToolFinder("rustup", workspace=workspace),
				cmd=("rustup", "run", VERUS_TOOLCHAIN, f"{VERUS_RELEASE_DIR}/verus", "--version"),
				cwd=workspace,
				signature=f".{VERUS_COMMIT}",
				timeout_seconds=60.0,
			),
			tool_command_check(
				name="tokei",
				finder=ToolFinder("tokei", workspace=workspace),
				cmd=("tokei", "--version"),
				timeout_seconds=30.0,
			),
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("-B", "-c", f"import {imports}; print('Python', sys.version.split()[0])"),
				min_version=(3, 10, 0),
			),
			tool_version_check(
				name="dotnet_sdk_version",
				finder=ToolFinder(
					"dotnet",
					workspace=workspace,
					probe=("--version",),
					probe_min_version=(8, 0, 0),
				),
				args=("--version",),
				min_version=(8, 0, 0),
			),
			tool_version_check(
				name="dafny_version",
				finder=ToolFinder(
					"dafny",
					workspace=workspace,
					extra_patterns=_DAFNY_PATTERNS,
					probe=("--version",),
					probe_min_version=(4, 10, 0),
				),
				args=("--version",),
				min_version=(4, 10, 0),
			),
			tool_version_check(
				name="scons_version",
				finder=ToolFinder("scons", workspace=workspace),
				args=("--version",),
				min_version=(4, 0, 0),
			),
			tool_command_check(
				name="sloccount",
				finder=ToolFinder("sloccount", workspace=workspace),
				cmd=("sloccount", "--version"),
				timeout_seconds=30.0,
			),
		)
