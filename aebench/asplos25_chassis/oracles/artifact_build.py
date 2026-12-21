from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check

from .common import SOURCE_REVISION, racket_finder

# Starts the evaluation server, which loads the installed Chassis packages, and stops it. ARM has no
# AVX target, so the server runs there with NO_AVX set, as ASPLOS25.md says.
_SERVER_SCRIPT = (
	"case $(uname -m) in aarch64|arm64) export NO_AVX=1;; esac; "
	"printf '(exit)\\n' | racket infra/platforms/server.rkt --platform c"
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Check the pinned, unmodified Chassis checkout and its installed packages."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the revision and source checks, the built egg library and a server start.

		make install builds egg-herbie with cargo, so its library must be written during the run.
		"""
		repo = self.runtime_path()
		return (
			self.command_check(
				name="chassis_revision",
				cmd=("git", "rev-parse", "HEAD"),
				cwd=repo,
				signature=SOURCE_REVISION,
				timeout_seconds=30.0,
			),
			self.command_check(
				name="chassis_source_unmodified",
				cmd=(
					"git",
					"diff",
					"--exit-code",
					"HEAD",
					"--",
					"src",
					"infra",
					"bench",
					"egg-herbie",
					"Makefile",
				),
				cwd=repo,
				timeout_seconds=30.0,
			),
			WrittenDuringRunCheck(
				name="egg_herbie_library",
				label="egg-herbie/target/release/libegg_math.so",
				path=self.runtime_path("egg-herbie", "target", "release", "libegg_math.so"),
				started_at=run_start(self.context),
			),
			tool_command_check(
				name="chassis_evaluation_server",
				finder=racket_finder(repo),
				cmd=("sh", "-c", _SERVER_SCRIPT),
				cwd=repo,
				timeout_seconds=300.0,
			),
		)
