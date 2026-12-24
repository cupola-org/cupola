from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from evaluator.oracles.freshness import WrittenDuringRunCheck
from evaluator.oracles.oracle_checks_runtime import RuntimePath
from evaluator.oracles.reporting import BaseCheck


def written_during_run(
	relative_paths: Sequence[str], started_at: datetime | None
) -> list[BaseCheck]:
	"""Returns one WrittenDuringRunCheck per workspace-relative evidence file.

	docker cp keeps the time a log was last written in its container, which is during the run
	for the logs of a run.
	"""
	return [
		WrittenDuringRunCheck(
			name=f"{relative.rsplit('/', 1)[-1].replace('-', '_').replace('.', '_')}_fresh",
			label=relative,
			path=RuntimePath.from_parts(relative),
			started_at=started_at,
		)
		for relative in relative_paths
	]
