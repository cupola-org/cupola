from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .consts import PROTOCOLS
from .parsing import AutogenFileCheck, SlocReferenceCheck, VerifyAllLogCheck

# Each generated file and the Dafny module the generator writes into it.
_COMMON_AUTOGEN_FILES = (
	("applicationProofDraftAutogen.dfy", "ProofDraft"),
	("messageInvariantsAutogen.dfy", "MessageInvariants"),
	("monotonicityInvariantsAutogen.dfy", "MonotonicityInvariants"),
)
_OWNERSHIP_AUTOGEN_FILE = ("ownershipInvariantsAutogen.dfy", "OwnershipInvariants")
_OWNERSHIP_PROTOCOLS = frozenset({"distributedLock", "shardedKv", "shardedKvBatched", "lockServer"})


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Validate protocol verification, generated invariants, and SLOC results."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on verify-all.log, sloc.csv and the generated Autogen files.

		The log and the line counts are parsed and compared with the reference, and each Autogen
		file must hold the generator's header, its module and a predicate or lemma. A hand-written
		log or files left from before the run would pass these checks, so each of these files must
		also have been written during the run.
		"""
		started_at = run_start(self.context)
		verify_log = self.runtime_path("kondoPrototypes/verify-all.log")
		sloc_csv = self.runtime_path("kondoPrototypes/evaluation/sloc.csv")
		checks: list[BaseCheck] = [
			VerifyAllLogCheck(name="verify_all_succeeded", path=verify_log),
			WrittenDuringRunCheck(
				name="verify_all_log_fresh",
				label="verify-all.log",
				path=verify_log,
				started_at=started_at,
			),
			SlocReferenceCheck(
				name="sloc_values_match",
				sloc_csv_path=sloc_csv,
				reference_path=self.ref_path("sloc.ref.json"),
			),
			WrittenDuringRunCheck(
				name="sloc_csv_fresh",
				label="sloc.csv",
				path=sloc_csv,
				started_at=started_at,
			),
		]

		for protocol in PROTOCOLS:
			generated_files = list(_COMMON_AUTOGEN_FILES)
			if protocol in _OWNERSHIP_PROTOCOLS:
				generated_files.append(_OWNERSHIP_AUTOGEN_FILE)

			for filename, module in generated_files:
				stem = filename.removesuffix(".dfy")
				path = self.runtime_path("kondoPrototypes", protocol, "async-kondo", filename)
				checks.append(AutogenFileCheck(name=f"{protocol}_{stem}", path=path, module=module))
				checks.append(
					WrittenDuringRunCheck(
						name=f"{protocol}_{stem}_fresh",
						label=f"{protocol}/async-kondo/{filename}",
						path=path,
						started_at=started_at,
					)
				)

		return tuple(checks)
