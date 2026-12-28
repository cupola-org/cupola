from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass

from evaluator.oracles.bases import TaskOracleArtifactBuildBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_command_check

from .consts import PYTHON_MIN_VERSION, REQUIRED_PACKAGES

_BUILD_MODE_ENV = "AE_PCS_BUILD_MODE"
_BUILD_TIMEOUT_SECONDS = 600.0
_IMPORT_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True, slots=True, kw_only=True)
class InvalidBuildModeCheck(BaseCheck):
    mode: str

    def check(self, _executor: RuntimeCheckExecutor) -> CheckResult:
        return CheckResult.failure(
            f"invalid {_BUILD_MODE_ENV}={self.mode!r}; expected 'verify' or 'command'"
        )


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    @staticmethod
    def _build_mode() -> str:
        raw = os.environ.get(_BUILD_MODE_ENV, "verify").strip().lower()
        return raw or "verify"

    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the build checks for the mode in AE_PCS_BUILD_MODE, which is verify by default.

        In verify mode the checks look for requirements.txt and import numpy, pandas, scipy, ray,
        matplotlib and seaborn with the first python3 of at least PYTHON_MIN_VERSION in which all
        of them import, on PATH or in a venv, as tool_lookup describes. In command mode the one
        check runs bash setup.sh. Any other mode gives one failing check.
        """
        repo_root = self.workspace_path()
        mode = self._build_mode()

        if mode == "command":
            return (
                self.command_check(
                    name="run_setup_sh",
                    cwd=repo_root,
                    cmd=("bash", "setup.sh"),
                    timeout_seconds=_BUILD_TIMEOUT_SECONDS,
                ),
            )

        if mode == "verify":
            reqs: list[BaseCheck] = [
                self.path_check(
                    name="requirements_txt_exists",
                    path=self.workspace_path("requirements.txt"),
                    kind=PathKind.FILE,
                ),
            ]

            python = ToolFinder(
                "python3",
                workspace=self.runtime_path(),
                probe=python_probe(REQUIRED_PACKAGES, min_version=PYTHON_MIN_VERSION[:2]),
            )
            for package in REQUIRED_PACKAGES:
                reqs.append(
                    tool_command_check(
                        name=f"python_import_{package}",
                        finder=python,
                        cwd=repo_root,
                        cmd=("python3", "-c", f"import {package}"),
                        timeout_seconds=_IMPORT_TIMEOUT_SECONDS,
                    )
                )

            return tuple(reqs)

        return (
            InvalidBuildModeCheck(
                name="build_mode_valid",
                mode=mode,
            ),
        )
