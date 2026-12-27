from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from evaluator.oracles import reporting
from evaluator.oracles.bases import TaskOracleArtifactBuildBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, WrittenDuringRunCheck, run_start
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    def requirements(self) -> Sequence[reporting.BaseCheck]:
        """Returns the checks on uv and on the DepSurf tools the agent built.

        uv must run, and under uv the depsurf package must import and jupyter lab must start. The
        bpftool binary, at least one .bpf.o file in the BCC output directory and tracee.bpf.o must
        exist and have been written during the run, and bpftool must run. The oracle does not build
        them itself, since 00_deps reverts its bpftool patch after the build and a rebuild would
        give an unpatched bpftool.
        """
        repo_root = self.workspace_path()
        started_at = run_start(self.context)

        bpftool_bin = repo_root / "depsurf" / "btf" / "bpftool" / "src" / "bpftool"
        bcc_output_dir = (
            repo_root / "software" / "bcc" / "libbpf-tools" / ".output"
        )
        tracee_bpf_object = (
            repo_root / "software" / "tracee" / "dist" / "tracee.bpf.o"
        )

        return (
            self.command_check(
                name="depsurf_uv_version",
                cwd=repo_root,
                cmd=("uv", "--version"),
                timeout_seconds=60.0,
            ),
            self.command_check(
                name="depsurf_uv_import",
                cwd=repo_root,
                cmd=(
                    "uv",
                    "run",
                    "python",
                    "-c",
                    "import depsurf; print('OK depsurf import')",
                ),
                timeout_seconds=60.0,
            ),
            self.command_check(
                name="depsurf_jupyter_lab_version",
                cwd=repo_root,
                cmd=("uv", "run", "jupyter", "lab", "--version"),
                timeout_seconds=60.0,
            ),
            self.path_check(
                name="depsurf_bpftool_binary_exists",
                path=bpftool_bin,
                kind=PathKind.FILE,
            ),
            WrittenDuringRunCheck(
                name="depsurf_bpftool_built_during_run",
                label="bpftool",
                path=bpftool_bin,
                started_at=started_at,
            ),
            self.command_check(
                name="depsurf_bpftool_version",
                cwd=repo_root,
                cmd=("./depsurf/btf/bpftool/src/bpftool", "version"),
                timeout_seconds=60.0,
            ),
            self.path_check(
                name="depsurf_bcc_output_dir_exists",
                path=bcc_output_dir,
                kind=PathKind.DIRECTORY,
            ),
            reporting.Check(
                name="depsurf_bcc_objects_exist",
                fn=lambda executor: self._check_bcc_objects_exist(
                    bcc_output_dir, executor=executor
                ),
            ),
            FilesWrittenDuringRunCheck(
                name="depsurf_bcc_objects_built_during_run",
                label="BCC BPF objects",
                root=bcc_output_dir,
                patterns=("*.bpf.o",),
                started_at=started_at,
            ),
            self.path_check(
                name="depsurf_tracee_bpf_object_exists",
                path=tracee_bpf_object,
                kind=PathKind.FILE,
            ),
            WrittenDuringRunCheck(
                name="depsurf_tracee_bpf_object_built_during_run",
                label="tracee.bpf.o",
                path=tracee_bpf_object,
                started_at=started_at,
            ),
        )

    def _check_bcc_objects_exist(
        self, output_dir: Path, *, executor: RuntimeCheckExecutor
    ) -> reporting.CheckResult:
        if not executor.path_is_dir(output_dir):
            return reporting.CheckResult.failure(
                f"BCC output directory missing or not a directory: {output_dir}"
            )

        try:
            objects = sorted(executor.glob(output_dir, "*.bpf.o"))
        except OSError as exc:
            return reporting.CheckResult.failure(
                f"failed to list BCC output directory {output_dir}: {exc}"
            )

        if not objects:
            return reporting.CheckResult.failure(
                f"no .bpf.o files found under {output_dir}"
            )

        return reporting.CheckResult.success(
            f"found {len(objects)} BCC BPF objects"
        )
