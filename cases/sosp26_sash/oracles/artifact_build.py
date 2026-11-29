from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import CaseOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck

from .common import MWE_DIR, MWE_WARNING

# The dev image (`docker build --target dev -t sash .`) holds SaSh's
# dependencies in /app/.venv but not the project itself: INSTRUCTIONS.md mounts
# the checkout at /app. The oracle target mounts the workspace at /workspace
# instead, so import SaSh from its sources there. This runs the analyzer without
# writing to the workspace (no `uv run` / `uv tool install`).
_PYTHON = "/app/.venv/bin/python"
_ENV = {"PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}

# `sash` exits 1 whenever it reports issues, so drive cli_main directly, use the
# JSON formatter (no ANSI colors), and decide pass/fail on the report contents.
_DRIVER = """
import contextlib, io, json, sys
from sash.main import cli_main
script, warning, expect = sys.argv[1], sys.argv[2], sys.argv[3] == "present"
sys.argv = ["sash", "--json", script]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    try:
        cli_main()
    except SystemExit as exc:
        if exc.code not in (0, 1, None):
            sys.exit(f"sash exited with {exc.code}")
text = out.getvalue()
json.loads(text)  # a crash or partial report is not valid JSON
found = warning in text
print(("found" if found else "missing") + ": " + warning)
sys.exit(0 if found == expect else 1)
"""


class OracleArtifactBuild(CaseOracleArtifactBuildBase):
	"""Inside the agent-built `sash` image, SaSh runs and reproduces the minimal example."""

	def _mwe(self, name: str, script: str, expect: str) -> BaseCheck:
		return self.command_check(
			name=name,
			cmd=(_PYTHON, "-c", _DRIVER, f"{MWE_DIR}/{script}", MWE_WARNING, expect),
			env=_ENV,
			timeout_seconds=600.0,
		)

	def requirements(self) -> Sequence[BaseCheck]:
		return (
			self.command_check(
				name="python_deps_importable",
				cmd=(_PYTHON, "-c", "import z3, libdash, shasta, pash_annotations"),
				timeout_seconds=120.0,
			),
			self.command_check(
				name="sash_help",
				cmd=(
					_PYTHON,
					"-c",
					"import sys; from sash.main import cli_main; sys.argv = ['sash', '--help']; cli_main()",
				),
				env=_ENV,
				timeout_seconds=120.0,
			),
			# Artifact Functional: the buggy script warns about moving a deleted path...
			self._mwe("mwe_buggy_reports_warning", "posix.sh", "present"),
			# ...and the fixed version no longer does.
			self._mwe("mwe_fixed_omits_warning", "fixed.sh", "absent"),
		)
