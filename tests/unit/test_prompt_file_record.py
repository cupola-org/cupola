"""run_prompt_<task>.md holds the prompt the agent received, with its agent.toml's prompt_append."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from config import AppState, resolve_settings
from models import RunOptions
from project_config import load_project_config
from runtime.task_runner import run_task

_FIXTURE = Path(__file__).parents[1] / "integration" / "mock-task" / "fixture"


@pytest.mark.parametrize("append", [None, "Wait for every process that you start."])
def test_the_prompt_file_holds_what_the_agent_received(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, append: str | None
) -> None:
	monkeypatch.setenv("MOCK_API_KEY", "test-key")
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	agent_dir = project / "agents" / "echo_agent"
	agent_dir.mkdir(parents=True)
	toml = 'description = "test agent"\n'
	if append is not None:
		toml += f'prompt_append = """\n{append}"""\n'
	(agent_dir / "agent.toml").write_text(toml, encoding="utf-8")
	received_path = tmp_path / "received.txt"
	(agent_dir / "agent.sh").write_text(
		f"printf '%s' \"$PROMPT\" > '{received_path}'\n", encoding="utf-8"
	)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	output_dir = tmp_path / "output"

	run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(agent_type="echo_agent", model_name="m", allow_unsafe_local=True),
		save_path=output_dir,
	)

	saved = next(output_dir.glob("run_prompt_*.md")).read_text(encoding="utf-8")
	assert ("## Agent Append" in saved) == (append is not None)
	body = saved.split("## System Prompt\n\n", 1)[1]
	body = body.replace("## Initial Prompt\n\n", "").replace("## Agent Append\n\n", "")
	assert body.strip() == received_path.read_text(encoding="utf-8")
