"""The run metadata is written before the agent starts, never changes, and holds no secrets."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from config import AppState, resolve_settings
from models import AgentResult, RunOptions
from project_config import load_project_config
from runtime.task_runner import run_task

_FIXTURE = Path(__file__).parent / "mock-task" / "fixture"


def test_run_metadata_is_written_before_the_agent_starts(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setenv("MOCK_API_KEY", "secret-key-value")
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	output_dir = tmp_path / "output"
	seen_by_agent: dict[str, Any] = {}

	def fake_agent(*_args: Any, output_path: Path, model: str, **_kwargs: Any) -> AgentResult:
		# What the run metadata holds at the moment the agent starts.
		seen_by_agent.update(json.loads((output_dir / "run_metadata.json").read_text("utf-8")))
		output_path.write_text('{"type":"result"}\n', encoding="utf-8")
		return AgentResult(model=model, exit_code=0)

	monkeypatch.setattr("runtime.task_runner.run_agent", fake_agent)
	run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(agent_type="mock_agent", model_name="gpt-test", allow_unsafe_local=True),
		save_path=output_dir,
	)

	metadata_text = (output_dir / "run_metadata.json").read_text("utf-8")
	assert json.loads(metadata_text) == seen_by_agent
	assert seen_by_agent["case"] == "mock_apt_task"
	assert seen_by_agent["artifact"]["type"] == "local"
	assert seen_by_agent["agent"] == "mock_agent"
	assert seen_by_agent["model"] == "gpt-test"
	assert seen_by_agent["trace_format"] == "raw"
	assert seen_by_agent["agent_version"] is None
	assert seen_by_agent["agent_version_error"] == (
		"agent 'mock_agent' sets no version_command in agent.toml"
	)
	assert seen_by_agent["monitors"] == []
	assert seen_by_agent["monitor_dir"] is None
	assert seen_by_agent["file_events"] is None
	assert seen_by_agent["runtime"] == {
		"mode": "local",
		"image": None,
		"image_id": None,
		"timeout_ms": seen_by_agent["runtime"]["timeout_ms"],
	}
	assert set(seen_by_agent) >= {
		"command_line",
		"workspace",
		"reasoning_effort",
		"workdir_snapshots",
		"framework",
		"started_at",
	}
	assert "secret-key-value" not in metadata_text
