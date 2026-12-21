from __future__ import annotations

import pytest

from cli import cli_main


@pytest.mark.parametrize("command", ["run", "monitor"])
@pytest.mark.parametrize(
	("options", "missing"),
	[(["--model", "m"], "--agent"), (["--agent", "claude"], "--model")],
	ids=["no-agent", "no-model"],
)
def test_missing_agent_or_model_is_a_usage_error(
	command: str, options: list[str], missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
	with pytest.raises(SystemExit) as exc:
		cli_main(["task", command, "some_task", *options])

	assert exc.value.code == 2
	assert f"the following arguments are required: {missing}" in capsys.readouterr().err
