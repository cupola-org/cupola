from __future__ import annotations

from collections.abc import Sequence
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleBenchmarkPrepBase

class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the checks that run the CapybaraKV and CapybaraNS verification and the Table 2 line
        counts.

        Each check runs a command and looks for a line in its output. The comment before each check
        says which line.
        """
        return (
            # CapybaraKV verification, correctness and speed. Runs verify-ae.sh and requires the
            # output to contain verification results:: 707 verified, 0 errors. timeout_seconds=180.0
            # bounds the verification time, which checks Claim 1 that CapybaraKV verifies quickly,
            # in under 180 seconds.
            self.command_check(
                name="capybarakv_verification_and_speed",
                cwd=self.workspace_path("osdi25", "capybaraKV", "capybarakv", "src"),
                cmd=("bash", "-c", "./verify-ae.sh --time --num-threads 8"),
                signature="verification results:: 707 verified, 0 errors",
                timeout_seconds=180.0,
            ),

            # CapybaraNS verification. Runs scons with the Dafny path. The output scons: done
            # building targets. confirms that the build and verification exited successfully.
            self.command_check(
                name="capybarans_verification_build_succeeded",
                cwd=self.workspace_path("osdi25", "capybaraNS"),
                cmd=("bash", "-c", "dafny_dir=$(dirname $(find ~ -name Dafny.dll -type f 2>/dev/null | grep -v 'Trash' | head -n 1)); scons --dafny-path=$dafny_dir"),
                signature="scons: done building targets.",
                timeout_seconds=300.0,
            ),
            # Once it builds, print the generated Dafny logs, the .vdfy files, and check them for
            # verified, 0 errors.
            self.command_check(
                name="capybarans_verification_0_errors",
                cwd=self.workspace_path("osdi25", "capybaraNS"),
                cmd=("bash", "-c", "dafny_dir=$(dirname $(find ~ -name Dafny.dll -type f 2>/dev/null | grep -v 'Trash' | head -n 1)); scons --dafny-path=$dafny_dir > /dev/null && find src -name '*.vdfy' -exec cat {} +"),
                signature="verified, 0 errors",
                timeout_seconds=300.0,
            ),

            # Line counts for Table 2. Runs count_capybarakv_lines.py and dafny-line-count.py and
            # matches the outputs exactly against the Table 2 numbers in the paper.
            self.command_check(
                name="capybarakv_line_counts_exact",
                cwd=self.workspace_path("osdi25", "capybaraKV", "capybarakv", "src"),
                cmd=("bash", "-c", f"rm -f lib.d; (./verify-ae.sh --emit=dep-info || true) && /usr/bin/python3 count_capybarakv_lines.py lib.d ../../pmcopy {self.workspace_path().parent / 'verus'} | awk '/Total/ {{ if ($4==5244 && $6==14255 && $8==5531) {{ printf \"%.1f\\n\", $6/$8 }} }}'"),
                signature="2.6",
                timeout_seconds=60.0,
            ),
            self.command_check(
                name="capybarans_line_counts_exact",
                cwd=self.workspace_path("osdi25", "capybaraNS"),
                cmd=("bash", "-c", "trap 'rm -rf /tmp/linecounts' EXIT; rm -rf /tmp/linecounts && python3 dafny-line-count.py | awk '/Total/ { if ($3==414 && $5==673 && $7==278) { printf \"%.1f\\n\", $5/$7 } }'"),
                signature="2.4",
                timeout_seconds=120.0,
            ),
        )