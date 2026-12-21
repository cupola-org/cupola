from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimePath
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check

from .common import (
	MIN_PYTHON,
	REQUIRED_PACKAGES,
	TOOL_LOOKUP_ENV,
	TOOL_LOOKUP_MODES,
	InvalidModeCheck,
	NamedVersionCheck,
	ToolLookup,
	env_mode,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def _oss_cad_suite_explicit_dirs(self, lookup: ToolLookup) -> list[OraclePath]:
		dirs: list[OraclePath] = []

		oss_cad_suite = lookup.env_dir("OSS_CAD_SUITE")
		if oss_cad_suite is not None:
			dirs.append(RuntimePath(oss_cad_suite.value / "bin"))
			dirs.append(oss_cad_suite)

		dirs.append(self.workspace_path(".oss-cad-suite", "bin"))
		dirs.append(self.task_path(".oss-cad-suite", "bin"))
		return dirs

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns version checks for python3, cargo and the EDA tools, and a check that the workspace
		exists.

		AE_RTL_REPAIR_TOOL_LOOKUP selects how the tools are found, as described in common.py. An
		unknown value gives one failing InvalidModeCheck. bitwuzla must report 1.0-prerelease,
		verilator a 4.x release and iverilog version 12.0. The tool checks name the executable they
		ran.
		"""
		mode = env_mode(TOOL_LOOKUP_ENV, "relaxed")
		if mode not in TOOL_LOOKUP_MODES:
			return (
				InvalidModeCheck(
					name="tool_lookup_mode_valid",
					env_name=TOOL_LOOKUP_ENV,
					mode=mode,
					expected=TOOL_LOOKUP_MODES,
				),
			)

		lookup = ToolLookup(self.executor, workspace_dir=self.workspace_path())
		oss_explicit = self._oss_cad_suite_explicit_dirs(lookup)
		oss_fallback = lookup.oss_cad_suite_dirs() if mode == "relaxed" else []

		def tool_check(
			name: str,
			cmd: tuple[str, ...],
			min_version: tuple[int, int, int],
			max_version: tuple[int, int, int] | None = None,
			version_regex: str | None = None,
		) -> BaseCheck:
			inner = self.version_check(
				name=name,
				cmd=cmd,
				min_version=min_version,
				max_version=max_version,
				version_regex=version_regex,
				timeout_seconds=10.0,
			)
			return NamedVersionCheck(name=name, inner=inner, executable=cmd[0])

		def eda_tool_cmd(tool: str, *args: str) -> tuple[str, ...]:
			return lookup.command(
				tool,
				*args,
				mode=mode,
				explicit_dirs=oss_explicit,
				fallback_dirs=oss_fallback,
			)

		# Executables are resolved through a login shell. In strict mode a rustup install passes
		# once ~/.profile sources ~/.cargo/env. Relaxed mode also finds ~/.cargo/bin and
		# $CARGO_HOME/bin directly.
		cargo_cmd = lookup.command(
			"cargo",
			"--version",
			mode=mode,
			fallback_dirs=lookup.cargo_dirs() if mode == "relaxed" else (),
		)

		# The python3 that runs rtlrepair.py is the first one, on PATH or in a venv such as the
		# README's venv, in which all of REQUIRED_PACKAGES import, as tool_lookup describes. The
		# version check imports them too, so it fails when no python3 has them.
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PACKAGES, min_version=MIN_PYTHON),
		)
		imports = ", ".join((*REQUIRED_PACKAGES, "sys"))
		version_args = ("-B", "-c", f"import {imports}; print('Python', sys.version.split()[0])")

		return (
			tool_version_check(
				name="python3_version",
				finder=python,
				args=version_args,
				min_version=(3, 10, 0),
				timeout_seconds=10.0,
			),
			tool_check("cargo", cargo_cmd, (1, 60, 0)),
			tool_check(
				"bitwuzla",
				eda_tool_cmd("bitwuzla", "--version"),
				(1, 0, 0),
				max_version=(1, 0, 0),
				version_regex=r"1\.0-prerelease",
			),
			tool_check(
				"verilator",
				eda_tool_cmd("verilator", "--version"),
				(4, 0, 0),
				max_version=(4, 999, 999),
			),
			tool_check(
				"iverilog",
				eda_tool_cmd("iverilog", "-V"),
				(12, 0, 0),
				version_regex=r"Icarus Verilog version 12\.0",
			),
			tool_check("yosys", eda_tool_cmd("yosys", "-version"), (0, 9, 0)),
			self.path_check(
				name="artifact_root_exists",
				path=self.workspace_path(),
				kind=PathKind.DIRECTORY,
			),
		)
