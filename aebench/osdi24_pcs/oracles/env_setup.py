from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check

from .consts import PYTHON_MIN_VERSION, REQUIRED_PACKAGES


class OracleEnvSetup(TaskOracleEnvSetupBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the checks on python3, its pip and the repository root.

        The Python checks use the first python3 of at least PYTHON_MIN_VERSION in which all of
        REQUIRED_PACKAGES import, on PATH or in a venv, as tool_lookup describes. The version check
        imports them too, so it fails when no python3 has them.
        """
        python = ToolFinder(
            "python3",
            workspace=self.runtime_path(),
            probe=python_probe(REQUIRED_PACKAGES, min_version=PYTHON_MIN_VERSION[:2]),
        )
        imports = ", ".join((*REQUIRED_PACKAGES, "sys"))
        return (
            tool_version_check(
                name="python3_version",
                finder=python,
                args=("-B", "-c", f"import {imports}; print('Python', sys.version.split()[0])"),
                min_version=PYTHON_MIN_VERSION,
            ),
            tool_version_check(
                name="pip_available",
                finder=python,
                args=("-m", "pip", "--version"),
                min_version=(0, 0, 0),
                optional=True,
            ),
            self.path_check(
                name="repo_root_exists",
                path=self.workspace_path(),
                kind=PathKind.DIRECTORY,
            ),
        )
