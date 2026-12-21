from __future__ import annotations

from collections.abc import Sequence
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleBenchmarkPrepBase
from evaluator.oracles.checks import PathCheck, PathKind

from .common import find_outputs_dir

class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
    def requirements(self) -> Sequence[BaseCheck]:
        checks: list[BaseCheck] = []

        # The output folder exists. It is located by its contents, wherever the agent created it.
        outputs_dir = find_outputs_dir(self.workspace_path(), executor=self.executor)
        checks.append(
            PathCheck(
                name="local_outputs_dir_exists",
                path=outputs_dir or self.workspace_path() / "outputs",
                kind=PathKind.DIRECTORY,
            )
        )
        return tuple(checks)