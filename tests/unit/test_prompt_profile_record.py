"""The run records the prompt profile the agent's prompt was built from."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from config import AppState, resolve_settings
from models import PromptProfile, RunOptions
from project_config import load_project_config
from runtime.task_runner import run_task

_FIXTURE = Path(__file__).parents[1] / "integration" / "mock-task" / "fixture"


@pytest.mark.parametrize(
	"requested",
	[None, PromptProfile.ARTIFACT_EVAL_V1, PromptProfile.ARTIFACT_EVAL_LOCAL_V1],
)
def test_the_run_records_the_resolved_profile(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested: PromptProfile | None
) -> None:
	# The fixture task runs locally and asks for artifact-eval-v1, which resolves to the local one.
	monkeypatch.setenv("MOCK_API_KEY", "test-key")
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	agent_dir = project / "agents" / "echo_agent"
	agent_dir.mkdir(parents=True)
	(agent_dir / "agent.toml").write_text('description = "test agent"\n', encoding="utf-8")
	(agent_dir / "agent.sh").write_text("echo done\n", encoding="utf-8")
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	output_dir = tmp_path / "output"

	result = run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(
			agent_type="echo_agent",
			model_name="m",
			allow_unsafe_local=True,
			prompt_profile=requested,
		),
		save_path=output_dir,
	)

	resolved = PromptProfile.ARTIFACT_EVAL_LOCAL_V1
	assert result.runtime_result.prompt_profile == resolved
	line = (output_dir / "result.jsonl").read_text(encoding="utf-8").splitlines()[-1]
	assert json.loads(line)["prompt_profile"] == resolved.value
	prompt = next(output_dir.glob("run_prompt_*.md")).read_text(encoding="utf-8")
	assert f"- Profile: `{resolved.value}`" in prompt
