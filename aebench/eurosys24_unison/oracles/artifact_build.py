from __future__ import annotations

import os
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from evaluator.oracles.bases import TaskOracleArtifactBuildBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, read_mtimes, run_start
from evaluator.oracles.oracle_checks_runtime import (
    RuntimeCheckExecutor,
    RuntimePath,
    check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

from .consts import (
    BUILD_MODE_ENV,
    BUILD_TIMEOUT_SECONDS,
    ENABLE_MODULES,
    FAT_TREE_BINARY_DIR,
    FAT_TREE_BINARY_GLOB,
    MAKE_JOBS_CAP,
    MTP_LIBRARY_DIR,
    MTP_LIBRARY_GLOB,
    find_repo_root,
    repo_path,
)


def _records_mtp_fat_tree_build(script: str) -> bool:
    """Recognize the configure and build commands logged by the accuracy driver."""
    mtp_configured = False
    for line in script.splitlines():
        try:
            argv = shlex.split(line, comments=True)
        except ValueError:
            continue
        if len(argv) < 2 or PurePosixPath(argv[0]).name != "ns3":
            continue
        if argv[1] in {"clean", "configure"}:
            mtp_configured = (
                argv[1] == "configure"
                and "--enable-mtp" in argv[2:]
                and "--disable-mtp" not in argv[2:]
            )
        if mtp_configured and argv[1:3] == ["build", "fat-tree"]:
            return True
    return False


@dataclass(frozen=True, slots=True, kw_only=True)
class MtpBuildEvidenceCheck(BaseCheck):
    """Check a fresh MTP library or the accuracy driver's recorded MTP build commands."""

    repo_root: RuntimePath
    started_at: datetime | None

    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        if self.started_at is None:
            return CheckResult.failure("No run start is known for the MTP build evidence")
        try:
            outputs = read_mtimes(
                self.repo_root,
                (f"{MTP_LIBRARY_DIR}/{MTP_LIBRARY_GLOB}", "results/accuracy-*.sh"),
                executor,
            )
        except OSError as exc:
            return CheckResult.failure(str(exc))

        start = int(self.started_at.timestamp())
        for relative, mtime in outputs.items():
            if mtime < start:
                continue
            if relative.startswith(f"{MTP_LIBRARY_DIR}/"):
                return CheckResult.success(f"Fresh MTP library at {relative}")
            try:
                commands = check_read_file_text(
                    repo_path(self.repo_root, relative), executor=executor
                )
            except (OSError, UnicodeError):
                continue
            if _records_mtp_fat_tree_build(commands):
                return CheckResult.success(f"{relative} records an MTP-enabled fat-tree build")

        return CheckResult.failure(
            "No fresh MTP library or accuracy command log recording an MTP-enabled fat-tree build"
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class InvalidBuildModeCheck(BaseCheck):
    mode: str

    def check(self, _executor: RuntimeCheckExecutor) -> CheckResult:
        return CheckResult.failure(
            f"invalid {BUILD_MODE_ENV}={self.mode!r}; expected 'verify' or 'command'"
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class GlobPresentCheck(BaseCheck):
    """Fail unless at least one path matching pattern exists under directory."""

    directory: RuntimePath
    pattern: str
    missing_message: str

    def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
        if not executor.path_is_dir(self.directory):
            return CheckResult.failure(f"missing directory: {self.directory}")
        matches = sorted(
            path
            for path in executor.glob(self.directory, self.pattern)
            if executor.path_is_file(RuntimePath.from_parts(path.as_posix()))
        )
        if not matches:
            return CheckResult.failure(
                f"{self.missing_message} (no {self.pattern!r} under {self.directory})"
            )
        return CheckResult.success(message=f"found {matches[0].name}")


def _make_jobs() -> int:
    """Limit ns-3 and ninja parallelism. exp.py builds with no limit on parallelism."""
    cpu_count = os.cpu_count() or 1
    return max(1, min(cpu_count, MAKE_JOBS_CAP))


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    @staticmethod
    def _build_mode() -> str:
        raw = os.environ.get(BUILD_MODE_ENV, "verify").strip().lower()
        return raw or "verify"

    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the checks on the Unison ns-3 build, chosen by the AE_UNISON_BUILD_MODE variable.

        In verify mode, the default, the ns3 driver, the mtp module sources, the build directory,
        and a fresh optimized fat-tree binary must exist. If the accuracy driver leaves the
        sequential build in place, its command log records the earlier MTP configuration and
        build. Command mode rebuilds with --enable-mtp and checks the binary and library.
        """
        repo_root = find_repo_root(self.executor)
        mode = self._build_mode()
        binary_dir = repo_path(repo_root, FAT_TREE_BINARY_DIR)

        if mode == "command":
            # The upstream README and exp.py run ./ns3 configure -d optimized --enable-modules=...
            # --enable-mtp, then ./ns3 build fat-tree.
            jobs = _make_jobs()
            return (
                self.command_check(
                    name="ns3_configure_mtp",
                    cwd=repo_root,
                    cmd=(
                        "./ns3",
                        "configure",
                        "-d",
                        "optimized",
                        f"--enable-modules={ENABLE_MODULES}",
                        "--enable-mtp",
                    ),
                    timeout_seconds=BUILD_TIMEOUT_SECONDS,
                ),
                self.command_check(
                    name="ns3_build_fat_tree",
                    cwd=repo_root,
                    cmd=("./ns3", "build", "fat-tree", "-j", str(jobs)),
                    timeout_seconds=BUILD_TIMEOUT_SECONDS,
                ),
                GlobPresentCheck(
                    name="fat_tree_binary_built",
                    directory=binary_dir,
                    pattern=FAT_TREE_BINARY_GLOB,
                    missing_message="fat-tree optimized binary not built",
                ),
                GlobPresentCheck(
                    name="mtp_library_built",
                    directory=repo_path(repo_root, MTP_LIBRARY_DIR),
                    pattern=MTP_LIBRARY_GLOB,
                    missing_message="Unison MTP library not built (--enable-mtp)",
                ),
            )

        if mode == "verify":
            return (
                self.path_check(
                    name="ns3_driver_exists",
                    path=repo_path(repo_root, "ns3"),
                    kind=PathKind.FILE,
                ),
                self.path_check(
                    name="mtp_module_exists",
                    path=repo_path(repo_root, "src", "mtp", "CMakeLists.txt"),
                    kind=PathKind.FILE,
                ),
                self.path_check(
                    name="build_dir_exists",
                    path=repo_path(repo_root, "build"),
                    kind=PathKind.DIRECTORY,
                ),
                FilesWrittenDuringRunCheck(
                    name="accuracy_build_written_during_run",
                    label="optimized fat-tree binary from the accuracy run",
                    root=repo_root,
                    patterns=(f"{FAT_TREE_BINARY_DIR}/{FAT_TREE_BINARY_GLOB}",),
                    started_at=run_start(self.context),
                ),
                MtpBuildEvidenceCheck(
                    name="mtp_accuracy_build_evidence",
                    repo_root=repo_root,
                    started_at=run_start(self.context),
                ),
            )

        return (
            InvalidBuildModeCheck(
                name="build_mode_valid",
                mode=mode,
            ),
        )
