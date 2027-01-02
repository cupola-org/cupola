from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.reporting import BaseCheck

from .consts import (
	CMAKE_MIN_VERSION,
	GPP_MIN_VERSION,
	REQUIRED_SCRIPTS,
	RUSTC_MIN_VERSION,
	find_repo_root,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks the toolchain versions from the README prerequisites and the repo layout.

		rustc and cargo must be 1.80.0 or later, cmake 3.22.0 or later and g++ 11.0.0 or later. The
		g++ check is optional. The repo root must hold README.md, Cargo.toml and the scripts in
		REQUIRED_SCRIPTS.
		"""
		repo_root = find_repo_root(self.workspace_path())

		checks: list[BaseCheck] = [
			self.version_check(
				name="rustc_version",
				cmd=("rustc", "--version"),
				min_version=RUSTC_MIN_VERSION,
				timeout_seconds=30.0,
			),
			self.version_check(
				name="cargo_version",
				cmd=("cargo", "--version"),
				min_version=(1, 80, 0),
				timeout_seconds=30.0,
			),
			self.version_check(
				name="cmake_version",
				cmd=("cmake", "--version"),
				min_version=CMAKE_MIN_VERSION,
				timeout_seconds=30.0,
			),
			self.version_check(
				name="gpp_version",
				cmd=("g++", "--version"),
				min_version=GPP_MIN_VERSION,
				timeout_seconds=30.0,
				# On macOS hosts Apple Clang answers to g++. The preferred AE environment is Ubuntu
				# 22.04.
				optional=True,
			),
			self.path_check(
				name="repo_root_exists",
				path=repo_root,
				kind=PathKind.DIRECTORY,
			),
			self.path_check(
				name="readme_exists",
				path=repo_root / "README.md",
				kind=PathKind.FILE,
			),
			self.path_check(
				name="cargo_toml_exists",
				path=repo_root / "Cargo.toml",
				kind=PathKind.FILE,
			),
		]

		for rel in REQUIRED_SCRIPTS:
			safe = rel.replace(".", "_").replace("/", "_")
			checks.append(
				self.path_check(
					name=f"script_{safe}",
					path=repo_root / rel,
					kind=PathKind.FILE,
				)
			)

		return tuple(checks)
