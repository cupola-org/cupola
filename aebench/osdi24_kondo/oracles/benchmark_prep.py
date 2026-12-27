from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase, PathKind
from evaluator.oracles.reporting import BaseCheck

from .consts import PROTOCOLS
from .parsing import ProtocolManifestCheck

# make z3-ubuntu in local-dafny downloads the Z3 that Dafny verifies with, and the clean checkout
# has none.
_Z3_PATH = "./local-dafny/Binaries/z3/bin/z3-4.12.1"
_Z3_SIGNATURE = "Z3 version 4.12.1"
_Z3_CHECK_TIMEOUT_SECONDS = 30.0

_REQUIRED_SYNC_FILES = (
	"applicationProof.dfy",
	"spec.dfy",
	"system.dfy",
	"verify",
)

_REQUIRED_MANUAL_FILES = (
	"applicationProof.dfy",
	"spec.dfy",
	"verify",
)

_REQUIRED_ASYNC_KONDO_FILES = (
	"distributedSystem.dfy",
	"spec.dfy",
	"verify",
)


def _safe_name_part(value: str) -> str:
	return value.replace("/", "_").replace("-", "_").replace(".", "_")


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Check that Z3 is installed and Kondo's protocol inputs and evaluation drivers are staged."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check that Z3 runs, then file checks for the evaluation drivers and for every
		protocol in PROTOCOLS.

		The protocol files ship in the checkout, so only the Z3 that make z3-ubuntu installs shows
		that the agent prepared the verification runs.

		The drivers are verify-all, evaluation/eval.py and evaluation/file_sloc.py under
		kondoPrototypes, and evaluation/protocols.csv must list the same protocols as PROTOCOLS.
		Each protocol directory needs hosts.dfy and types.dfy, plus the Dafny files and verify
		script of its sync, manual and async-kondo variants.
		"""
		reqs: list[BaseCheck] = [
			self.command_check(
				name="z3_runs",
				cmd=(_Z3_PATH, "--version"),
				timeout_seconds=_Z3_CHECK_TIMEOUT_SECONDS,
				signature=_Z3_SIGNATURE,
			),
			self.path_check(
				name="verify_all_script",
				path=self.runtime_path("kondoPrototypes/verify-all"),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="evaluation_script",
				path=self.runtime_path("kondoPrototypes/evaluation/eval.py"),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="sloc_helper",
				path=self.runtime_path("kondoPrototypes/evaluation/file_sloc.py"),
				kind=PathKind.FILE,
			),
			ProtocolManifestCheck(
				name="protocol_manifest_matches_task",
				path=self.runtime_path("kondoPrototypes/evaluation/protocols.csv"),
			),
		]

		for protocol in PROTOCOLS:
			protocol_part = _safe_name_part(protocol)
			for filename in ("hosts.dfy", "types.dfy"):
				reqs.append(
					self.path_check(
						name=f"{protocol_part}_{_safe_name_part(filename)}",
						path=self.runtime_path("kondoPrototypes", protocol, filename),
						kind=PathKind.FILE,
					)
				)

			for variant, filenames in (
				("sync", _REQUIRED_SYNC_FILES),
				("manual", _REQUIRED_MANUAL_FILES),
				("async-kondo", _REQUIRED_ASYNC_KONDO_FILES),
			):
				variant_part = _safe_name_part(variant)
				for filename in filenames:
					reqs.append(
						self.path_check(
							name=f"{protocol_part}_{variant_part}_{_safe_name_part(filename)}",
							path=self.runtime_path("kondoPrototypes", protocol, variant, filename),
							kind=PathKind.FILE,
						)
					)

		return tuple(reqs)
