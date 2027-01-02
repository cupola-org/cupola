from __future__ import annotations

import re
from dataclasses import dataclass

from evaluator.oracles.oracle_checks_runtime import (
	RuntimeCheckExecutor,
	RuntimePath,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult


def _status_lines(text: str) -> list[str]:
	"""Return the non-empty, stripped lines of a <bench>.hash file, the validate.sh output."""
	return [line.strip() for line in text.splitlines() if line.strip()]


def _read_text(path: RuntimePath, executor: RuntimeCheckExecutor) -> str:
	"""Reads a saved result file from the workspace through the phase executor.

	Benchmark output may hold bytes that are not UTF-8. Such a file is read again as Latin-1, which
	keeps the ASCII status lines and markers the checks look for.
	"""
	try:
		return check_read_file_text(path, executor=executor)
	except UnicodeDecodeError:
		return check_read_file_text(path, encoding="latin-1", executor=executor)


# A term of the web-search index, one to three stems of lowercase ASCII letters, since process.sh
# keeps only letters and combine.sh joins up to three terms. The term is empty on the line for the
# empty stem, which process.sh emits for a document that starts with a non-letter.
_INDEX_TERM = re.compile(r"(?:[a-z]+(?: [a-z]+){0,2})?")


def _index_term(line: str) -> str | None:
	"""Return the term of a well-formed web-search index line, or None.

	merge.js writes each line as a term, a | separator and pairs of a URL and a count, as in
	"reus | 0/0/5/005.html 2 0/0/6/006.html 1".
	"""
	term, separator, postings = line.partition(" | ")
	if not separator or not _INDEX_TERM.fullmatch(term):
		return None
	fields = postings.split()
	if not fields or len(fields) % 2 or not all(count.isdigit() for count in fields[1::2]):
		return None
	return term


@dataclass(frozen=True, slots=True, kw_only=True)
class KoalaCorrectnessCheck(BaseCheck):
	"""Validate a benchmark's saved <bench>.hash, the validate.sh output.

	This follows the correct function in Koala's main.sh. The run is correct only if every status
	line ends in the token 0, or in another token of passing_statuses for a validator whose status
	does not decide correctness. It also requires the expected number of status lines, so no script
	was silently skipped on --min.
	"""

	path: RuntimePath
	expected_lines: int
	passing_statuses: frozenset[str] = frozenset({"0"})

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		file_name = self.path.value.name
		try:
			text = _read_text(self.path, executor)
		except OSError as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		lines = _status_lines(text)
		if not lines:
			return CheckResult.failure(f"{file_name} is empty (no validation status lines)")

		statuses = " or ".join(sorted(self.passing_statuses))
		bad: list[str] = []
		for line in lines:
			status = line.split()[-1]
			if status not in self.passing_statuses:
				bad.append(line)

		if bad:
			return CheckResult.failure(
				f"{file_name}: {len(bad)} of {len(lines)} status line(s) not {statuses} "
				f"(e.g. {bad[0]!r}) — benchmark did not pass validation"
			)

		if len(lines) != self.expected_lines:
			return CheckResult.failure(
				f"{file_name}: got {len(lines)} status line(s), expected "
				f"{self.expected_lines} — wrong number of scripts validated"
			)

		return CheckResult.success(
			message=(
				f"{file_name}: {len(lines)}/{self.expected_lines} scripts validated "
				f"(all status {statuses})"
			)
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class KoalaPassLogCheck(BaseCheck):
	"""Pass only if the harness log shows <bench> [pass] and never <bench> [fail].

	When validator_may_fail is set, a log that shows the run, Executing <bench>, but no verdict also
	passes. main.sh prints no verdict when validate.sh exits nonzero, which the web-search validator
	does on some legitimate runs, and another check then decides correctness from the outputs.
	"""

	path: RuntimePath
	bench: str
	validator_may_fail: bool = False

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		file_name = self.path.value.name
		try:
			text = _read_text(self.path, executor)
		except OSError as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		fail_marker = f"{self.bench} [fail]"
		pass_marker = f"{self.bench} [pass]"
		if fail_marker in text:
			return CheckResult.failure(f"{file_name} reports {fail_marker!r}")
		if pass_marker not in text:
			if self.validator_may_fail and f"Executing {self.bench}" in text:
				return CheckResult.success(
					message=f"{file_name} shows the {self.bench} run, with no harness verdict"
				)
			return CheckResult.failure(
				f"{file_name} does not contain {pass_marker!r} (harness verdict missing)"
			)
		return CheckResult.success(message=f"{file_name} reports {pass_marker!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class KoalaWebSearchIndexCheck(BaseCheck):
	"""Check the saved web-search index, which the web-search validator cannot judge.

	validate.sh queries 5 random index terms through query.sh, which stems those stems again and so
	misses some, and it passes an empty index, since it then samples no terms. This check requires at
	least min_lines well-formed index lines, with nearly all lines well formed, and compares like with
	like. Every term of three or more letters that starts a line, the terms validate.sh samples, must
	be indexed on its own as a stem, which is the line a query for that stem finds. combine.sh splices
	a few lines on each run, since its three sorts write to one pipe at once, and a spliced fragment
	such as ikimedia, cut from wikimedia, starts a line with no line of its own. Up to
	max_unmatched_percent percent of the distinct starting stems may therefore lack their own line.
	"""

	path: RuntimePath
	min_lines: int
	max_unmatched_percent: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		file_name = self.path.value.name
		try:
			text = _read_text(self.path, executor)
		except OSError as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		# merge.js ends lines with a newline only, and a URL may hold a character splitlines takes for a
		# line break, such as U+0085.
		lines = [line for line in text.split("\n") if line.strip()]
		terms = [term for term in map(_index_term, lines) if term is not None]
		if len(terms) < self.min_lines:
			return CheckResult.failure(
				f"{file_name}: {len(terms)} well-formed index line(s), expected at least "
				f"{self.min_lines}, so the index is empty or partial"
			)

		malformed = len(lines) - len(terms)
		if malformed * 100 > len(lines):
			return CheckResult.failure(
				f"{file_name}: {malformed} of {len(lines)} line(s) are not "
				"'<term> | <url> <count> ...'"
			)

		single = {term for term in terms if " " not in term}
		starts = {term.split(" ", 1)[0] for term in terms}
		starts = {stem for stem in starts if len(stem) > 2}
		unmatched = sorted(starts - single)
		if len(unmatched) * 100 > self.max_unmatched_percent * len(starts):
			return CheckResult.failure(
				f"{file_name}: {len(unmatched)} of {len(starts)} term(s) that start an index line "
				f"are not indexed on their own (e.g. {unmatched[0]!r}), more than "
				f"{self.max_unmatched_percent}%"
			)

		return CheckResult.success(
			message=(
				f"{file_name}: {len(terms)} index lines, {len(single)} single-stem terms, "
				f"{len(unmatched)} of {len(starts)} starting terms not indexed on their own"
			)
		)
