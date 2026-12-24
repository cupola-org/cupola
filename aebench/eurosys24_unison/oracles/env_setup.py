from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check

from .consts import (
    CMAKE_MIN_VERSION,
    GIT_MIN_VERSION,
    GPP_MIN_VERSION,
    MPI_MIN_VERSION,
    MPI_VERSION_REGEX,
    PYTHON_MIN_VERSION,
    REQUIRED_SCRIPTS,
    find_repo_root,
    repo_path,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Checks the README toolchain versions and that the repo root holds README.md and the drivers
        in REQUIRED_SCRIPTS.

        The minimum versions are in consts.py. The mpirun check is optional. python3 is the first
        one of at least PYTHON_MIN_VERSION, on PATH or in a venv, as tool_lookup describes.
        """
        repo_root = find_repo_root(self.executor)

        checks: list[BaseCheck] = [
            # Version checks for every README software dependency that can be probed locally. These
            # are Python, g++ or clang, Git, CMake, and OpenMPI.
            tool_version_check(
                name="python3_version",
                finder=ToolFinder(
                    "python3",
                    workspace=repo_root,
                    probe=python_probe((), min_version=PYTHON_MIN_VERSION[:2]),
                ),
                args=("--version",),
                min_version=PYTHON_MIN_VERSION,
                version_regex=r"Python\s+([0-9]+(?:\.[0-9]+){1,2})",
                timeout_seconds=30.0,
            ),
            tool_version_check(
                name="cmake_version",
                finder=ToolFinder("cmake", workspace=repo_root),
                args=("--version",),
                min_version=CMAKE_MIN_VERSION,
                version_regex=r"cmake version\s+([0-9]+(?:\.[0-9]+){1,2})",
                timeout_seconds=30.0,
            ),
            tool_version_check(
                name="gpp_version",
                finder=ToolFinder("g++", workspace=repo_root),
                args=("--version",),
                min_version=GPP_MIN_VERSION,
                # Parses GNU g++ output such as g++ (Ubuntu ...) 11.4.0, and Apple Clang called as
                # g++.
                timeout_seconds=30.0,
            ),
            tool_version_check(
                name="git_version",
                finder=ToolFinder("git", workspace=repo_root),
                args=("--version",),
                min_version=GIT_MIN_VERSION,
                version_regex=r"git version\s+([0-9]+(?:\.[0-9]+){1,2})",
                timeout_seconds=30.0,
            ),
            tool_version_check(
                name="mpirun_version",
                finder=ToolFinder("mpirun", workspace=repo_root),
                args=("--version",),
                min_version=MPI_MIN_VERSION,
                version_regex=MPI_VERSION_REGEX,
                timeout_seconds=30.0,
                # Functional accuracy, Unison MTP compared with default, does not need MPI. The
                # distributed, barrier, and nullmsg experiments do.
                optional=True,
            ),
            self.path_check(
                name="repo_root_exists",
                path=repo_root,
                kind=PathKind.DIRECTORY,
            ),
            self.path_check(
                name="readme_exists",
                path=repo_path(repo_root, "README.md"),
                kind=PathKind.FILE,
            ),
        ]

        for rel in REQUIRED_SCRIPTS:
            safe = rel.replace(".", "_").replace("/", "_")
            checks.append(
                self.path_check(
                    name=f"script_{safe}",
                    path=repo_path(repo_root, rel),
                    kind=PathKind.FILE,
                )
            )

        return tuple(checks)
