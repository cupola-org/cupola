"""What the shell monitor must report to the broker for one ordinary command.

The command is cat. It shows that stdin reaches the child, that the child's output comes back to the
agent unchanged, and that the broker is told about all of it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .conftest import CushRunner
from .fake_broker import FakeBroker

pytestmark = pytest.mark.cush

STDIN_TEXT = "hello from stdin\n"

# Set in the child's environment to show that only names are reported.
SECRET_NAME = "CUPOLA_TEST_SECRET"
SECRET_VALUE = "sk-value-that-must-never-be-reported"


def test_cat_reports_every_expected_message(
	cush: Path, broker: FakeBroker, run_cush: CushRunner, tmp_path: Path
) -> None:
	workdir = tmp_path / "workspace"
	workdir.mkdir()

	result = run_cush(
		["-c", "cat"],
		input=STDIN_TEXT,
		cwd=workdir,
		env={SECRET_NAME: SECRET_VALUE},
	)

	# What the agent saw. stdin reached cat, and its output came back untouched.
	assert result.returncode == 0
	assert result.stdout == STDIN_TEXT
	assert result.stderr == ""

	session = broker.wait_for_session()
	assert session.error is None

	# The full exchange. cat writes nothing to stderr, and an empty stream sends no message at all.
	assert session.kind_names == ["command_info", "started", "stdout", "end"]

	info = session.command_info
	assert info["argv"] == [str(cush), "-c", "cat"]
	assert info["cwd"] == str(workdir)
	assert isinstance(info["pid"], int) and info["pid"] > 0
	assert SECRET_NAME in info["env_keys"]
	assert SECRET_VALUE not in json.dumps(info)

	assert session.stdout == STDIN_TEXT.encode()
	assert session.stderr == b""
	assert session.end is not None
	assert session.end["exit_code"] == 0
	assert session.end["signal"] is None
	assert session.end["held_open"] == []
