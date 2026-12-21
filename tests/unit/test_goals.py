"""Task goals state the paper's claim, the outputs and their variation, and never name the grader."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

if sys.version_info >= (3, 11):
	import tomllib
else:  # pragma: no cover
	import tomli as tomllib

TASKS_DIR = Path(__file__).resolve().parents[2] / "aebench"
TASK_TOMLS = sorted(TASKS_DIR.glob("*/task.toml"))
GOAL_FIELDS = ("claim", "outputs", "variation")

# Phrases that name the grader, state a pass condition, or direct the agent's behavior.
FORBIDDEN = {
	"oracle": r"\boracles?\b",
	"reference value(s)": r"\breference values?\b",
	"the reference": r"\bthe reference\b",
	"ground truth": r"\bground[- ]truth\b",
	"grader": r"\bgraders?\b",
	"Pearson": r"\bpearson\b",
	"plus-minus sign": "\N{PLUS-MINUS SIGN}",
	">=": r">=",
	"<=": r"<=",
	"at least": r"\bat least\b",
	"at most": r"\bat most\b",
	"threshold": r"\bthresholds?\b",
	"tolerance": r"\btolerances?\b",
	"do not": r"\bdo not\b",
	"don't": r"\bdon't\b",
	"must": r"\bmust\b",
	"is/are scored, checked or compared": r"\b(?:is|are)(?: not)? (?:scored|checked|compared)\b",
}

# Exact phrases allowed only in the named field.
ALLOWED_PHRASES = {
	# The paper's own claim.
	("eurosys24_decarbonization_potential", "claim"): ("at least as much carbon",),
	# Goals the 2026-11-30 rewrite left unchanged. Revisit them when they are rewritten.
	("sosp23_acto", "claim"): (
		"reproduce the reference output tables",
		"test-oracle behavior",
	),
}


def _violations(task_id: str, field: str, text: str) -> list[str]:
	for phrase in ALLOWED_PHRASES.get((task_id, field), ()):
		text = text.replace(phrase, "")
	return [
		name for name, pattern in FORBIDDEN.items() if re.search(pattern, text, flags=re.IGNORECASE)
	]


def test_tasks_are_present() -> None:
	assert TASK_TOMLS


@pytest.mark.parametrize("task_toml", TASK_TOMLS, ids=lambda path: path.parent.name)
def test_goal_does_not_describe_the_grader(task_toml: Path) -> None:
	task_id = task_toml.parent.name
	goal = tomllib.loads(task_toml.read_text(encoding="utf-8"))["goal"]
	found = {
		field: hits for field in GOAL_FIELDS if (hits := _violations(task_id, field, goal[field]))
	}
	assert not found, f"{task_id} goal names the grader or a pass condition: {found}"


def test_allowed_phrase_is_removed_only_in_its_own_field() -> None:
	claim = "unlimited migration saves at least as much carbon as one migration"
	assert _violations("eurosys24_decarbonization_potential", "claim", claim) == []
	assert _violations("eurosys24_decarbonization_potential", "outputs", claim) == ["at least"]
	assert _violations("asplos24_gaia", "claim", claim) == ["at least"]
	assert _violations(
		"eurosys24_decarbonization_potential", "claim", claim + " by at least 5%"
	) == ["at least"]
