"""Task manifest serialization tests."""

from __future__ import annotations

from evaluator.authoring.task_spec import task_spec_to_toml
from models import TaskManifest


def _task(required_evidence: list[str] | None = None) -> TaskManifest:
	payload = {
		"id": "test_task",
		"goal": {
			"claim": "Verify the artifact builds correctly.",
			"outputs": "The binary exists and runs.",
			"variation": "None.",
		},
		"run": {
			"id": "test_task",
			"instructions": {},
			"runtime": {"mode": "local"},
		},
		"paper": {
			"url": "https://example.com/paper.pdf",
			"sha256": "0" * 64,
		},
	}
	if required_evidence is not None:
		payload["run"]["instructions"]["required_evidence"] = required_evidence
	return TaskManifest.model_validate(payload)


def test_task_spec_serializes_required_evidence_when_present() -> None:
	toml = task_spec_to_toml(_task(["Save stdout to table.txt", "Keep logs under logs/"]))

	assert 'required_evidence = ["Save stdout to table.txt", "Keep logs under logs/"]' in toml
	assert "[run.instructions]\n" in toml


def test_task_spec_omits_empty_required_evidence() -> None:
	toml = task_spec_to_toml(_task())

	assert "required_evidence" not in toml
