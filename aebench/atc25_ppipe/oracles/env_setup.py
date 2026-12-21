from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.checks import (
	PathCheck,
	PathKind,
	VersionCheck,
)
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check

from .consts import REQUIRED_PY_MODULES, conda_env_bin_dirs, conda_env_name


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks the tool versions and the repo layout.

		git and git-lfs must be 2.0.0 or later, python3 3.11.0 or later and conda 4.9.0 or later.
		The Gurobi check, 10.0.0 or later through gurobipy, is optional. The repo root must hold
		requirements.txt and the cluster-sim, milp_solver and data directories.

		The Python checks use the first python3 of at least 3.11 in which REQUIRED_PY_MODULES all
		import, on PATH, in a venv or in the conda env of the README, as tool_lookup describes. The
		version check imports them too, so it fails when no python3 has them.
		"""
		repo_root = self.workspace_path()
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			extra_patterns=conda_env_bin_dirs(conda_env_name()),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=(3, 11)),
		)
		imports = ", ".join((*REQUIRED_PY_MODULES, "sys"))

		return (
			VersionCheck(
				name="git",
				cmd=("git", "--version"),
				min_version=(2, 0, 0),
			),
			VersionCheck(
				name="git_lfs",
				cmd=("git-lfs", "--version"),
				min_version=(2, 0, 0),
				version_regex=r"git-lfs/(\d+\.\d+\.\d+)",
			),
			tool_version_check(
				name="python",
				finder=python,
				args=("-B", "-c", f"import {imports}; print('Python', sys.version.split()[0])"),
				min_version=(3, 11, 0),
			),
			tool_version_check(
				name="gurobi",
				finder=python,
				args=(
					"-B",
					"-c",
					"import gurobipy; print('.'.join(map(str, gurobipy.gurobi.version())))",
				),
				min_version=(10, 0, 0),
				optional=True,
			),
			VersionCheck(
                name="conda",
                cmd=("conda", "--version"),
                min_version=(4, 9, 0),
            ),
			PathCheck(
				name="repo_root_exists",
				path=repo_root,
				kind=PathKind.DIRECTORY,
			),
			PathCheck(
				name="requirements_txt_exists",
				path=repo_root / "requirements.txt",
				kind=PathKind.FILE,
			),
			PathCheck(
				name="cluster_sim_dir_exists",
				path=repo_root / "cluster-sim",
				kind=PathKind.DIRECTORY,
			),
			PathCheck(
				name="milp_solver_dir_exists",
				path=repo_root / "milp_solver",
				kind=PathKind.DIRECTORY,
			),
			PathCheck(
				name="data_dir_exists",
				path=repo_root / "data",
				kind=PathKind.DIRECTORY,
			),
		)