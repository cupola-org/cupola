from __future__ import annotations

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult


def _parse_csv(text: str) -> tuple[list[str], dict[str, list[str]]]:
	"""Parse a decarb output CSV into the header and the rows keyed by their first column.

	The first column is a row key, a zone code, latency, or migration label. The remaining columns
	are numeric and may be empty. Raises ValueError on an empty table, a row whose width differs
	from the header, or duplicate row keys.

	Every row must have the header's width, so callers can zip rows against the header and a short
	row cannot silently cut the comparison short.
	"""
	rows = list(csv.reader(text.splitlines()))
	rows = [r for r in rows if r]
	if len(rows) < 2:
		raise ValueError(f"expected a header + >=1 data row, got {len(rows)} row(s)")
	header = rows[0]
	body: dict[str, list[str]] = {}
	for r in rows[1:]:
		key = r[0]
		if len(r) != len(header):
			raise ValueError(f"row {key!r}: {len(r)} column(s), header has {len(header)}")
		if key in body:
			raise ValueError(f"duplicate row key {key!r}")
		body[key] = r[1:]
	return header, body


def _read_csv(
	path: OraclePath, executor: RuntimeCheckExecutor
) -> tuple[list[str], dict[str, list[str]]]:
	return _parse_csv(check_read_file_text(path, executor=executor))


def _label_mismatch(observed: Sequence[str], expected: Sequence[str]) -> str | None:
	"""Describe how the observed labels differ from the expected ones, or return None when they are
	identical.

	The claim checks read a table by position, so both the label set and its order must match before
	a claim checked over those labels means anything.
	"""
	if tuple(observed) == tuple(expected):
		return None
	missing = [x for x in expected if x not in observed]
	extra = [x for x in observed if x not in expected]
	if missing or extra:
		return f"missing {missing}, unexpected {extra}"
	return f"unexpected order: got {list(observed)}, expected {list(expected)}"


def _cells_match(observed: str, reference: str, rel_tol: float) -> bool:
	"""Numeric cells match within the relative tolerance. Other cells must match exactly as strings.
	"""
	obs, ref = observed.strip(), reference.strip()
	if obs == ref:
		return True
	try:
		o, r = float(obs), float(ref)
	except ValueError:
		return False
	return abs(o - r) <= max(abs(r) * rel_tol, 1e-9)


@dataclass(frozen=True, slots=True, kw_only=True)
class CsvNumericMatchCheck(BaseCheck):
	"""Compare a produced CSV against a committed reference.

	The header and row keys must be the same, and every cell must be equal, numeric cells within the
	relative tolerance.
	"""

	label: str
	observed_path: OraclePath
	reference_path: Path
	rel_tol: float
	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Compares the output CSV with the reference, the header, then the row keys, then each cell.

		A mismatch in the header or the row keys fails the check at once. Cell mismatches are
		collected, and the failure lists the first 8.
		"""
		try:
			ref_header, ref_rows = _read_csv(self.reference_path, executor)
		except (OSError, ValueError) as exc:
			return CheckResult.failure(f"{self.label}: reference unreadable: {exc}")
		try:
			obs_header, obs_rows = _read_csv(self.observed_path, executor)
		except OSError as exc:
			return CheckResult.failure(f"{self.label}: could not read output: {exc}")
		except ValueError as exc:
			return CheckResult.failure(f"{self.label}: malformed output CSV: {exc}")

		if obs_header != ref_header:
			return CheckResult.failure(
				f"{self.label}: header mismatch: got {obs_header}, expected {ref_header}"
			)

		missing = [k for k in ref_rows if k not in obs_rows]
		extra = [k for k in obs_rows if k not in ref_rows]
		if missing or extra:
			return CheckResult.failure(
				f"{self.label}: row-key mismatch (missing {missing[:5]}, extra {extra[:5]})"
			)

		errors: list[str] = []
		for key, ref_cells in ref_rows.items():
			obs_cells = obs_rows[key]
			# zip uses strict=True. Both tables have rows as wide as their headers, and the headers
			# already matched, so a length mismatch here is a bug in this code and says nothing
			# about the data.
			for col, o, r in zip(ref_header[1:], obs_cells, ref_cells, strict=True):
				if not _cells_match(o, r, self.rel_tol):
					errors.append(f"row {key!r} col {col!r}: got {o!r}, expected {r!r}")
			if len(errors) >= 8:
				break

		if errors:
			return CheckResult.failure(f"{self.label}: " + "; ".join(errors[:8]))

		return CheckResult.success(
			message=f"{self.label}: {len(ref_rows)} rows match reference within rel_tol {self.rel_tol}"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class OneVsInfSavingsCheck(BaseCheck):
	"""Check the spatial claim that unlimited migration, inf, saves at least as much carbon as a single
	migration, one, in every region.

	Every region is part of the claim, so a table missing regions fails and the claim is never
	reported as upheld over a subset.
	"""

	observed_path: OraclePath
	one_row: str
	inf_row: str
	expected_regions: Sequence[str]
	tol: float
	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			header, rows = _read_csv(self.observed_path, executor)
		except (OSError, ValueError) as exc:
			return CheckResult.failure(f"savings_mean.csv: {exc}")
		if self.one_row not in rows or self.inf_row not in rows:
			return CheckResult.failure(
				f"savings_mean.csv: missing {self.one_row!r}/{self.inf_row!r} rows"
			)
		if (mismatch := _label_mismatch(header[1:], self.expected_regions)) is not None:
			return CheckResult.failure(f"savings_mean.csv: region columns: {mismatch}")

		regions = header[1:]
		errors: list[str] = []
		for region, one_s, inf_s in zip(
			regions, rows[self.one_row], rows[self.inf_row], strict=True
		):
			try:
				one_v, inf_v = float(one_s), float(inf_s)
			except ValueError:
				errors.append(f"{region}: non-numeric ({one_s!r}/{inf_s!r})")
				continue
			if inf_v < one_v - self.tol:
				errors.append(f"{region}: inf {inf_v} < one {one_v}")

		if errors:
			return CheckResult.failure("inf>=one savings violated: " + "; ".join(errors))
		return CheckResult.success(
			message=f"unlimited migration >= single migration in all {len(regions)} regions"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class CapacityMonotonicCheck(BaseCheck):
	"""Check the spatial claim that emissions do not increase as idle capacity grows, within each
	latency budget.

	Each row is a latency budget and the columns are capacities. More spare capacity allows more
	shifting to cleaner regions. Empty cells are skipped.

	The capacity columns are checked before the sweep. The check reads them left to right as
	increasing capacity, so with columns dropped or reordered its result would mean nothing.
	"""

	observed_path: OraclePath
	expected_capacities: Sequence[str]
	expected_rows: Sequence[str]
	tol: float
	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			header, rows = _read_csv(self.observed_path, executor)
		except (OSError, ValueError) as exc:
			return CheckResult.failure(f"emissions.csv: {exc}")
		if (mismatch := _label_mismatch(header[1:], self.expected_capacities)) is not None:
			return CheckResult.failure(f"emissions.csv: capacity columns: {mismatch}")
		if (mismatch := _label_mismatch(list(rows), self.expected_rows)) is not None:
			return CheckResult.failure(f"emissions.csv: latency rows: {mismatch}")

		errors: list[str] = []
		for key, cells in rows.items():
			prev: float | None = None
			for cell in cells:
				s = cell.strip()
				if not s:
					continue
				try:
					v = float(s)
				except ValueError:
					errors.append(f"row {key!r}: non-numeric {s!r}")
					break
				if prev is not None and v > prev * (1 + self.tol) + self.tol:
					errors.append(f"row {key!r}: emissions rose {prev} -> {v} with more capacity")
					break
				prev = v

		if errors:
			return CheckResult.failure("capacity monotonicity violated: " + "; ".join(errors))
		return CheckResult.success(
			message=f"emissions non-increasing with capacity across all {len(rows)} latency rows"
		)
