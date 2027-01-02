"""trace follow takes the trace format from the run metadata."""

from __future__ import annotations

from pathlib import Path

import pytest

from trace_viewer import follow_trace


def test_follow_reads_the_format_from_the_run_metadata_while_the_run_is_live(
	tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setenv("COLUMNS", "120")
	# Claude Code events, but the config says raw. The config wins, so there is no guessing.
	(tmp_path / "run_metadata.json").write_text('{"trace_format": "raw"}', encoding="utf-8")
	(tmp_path / "runner_output.log").write_text(
		'{"type":"system","subtype":"init"}\nplain\n', encoding="utf-8"
	)
	(tmp_path / "task_result.json").write_text("{}", encoding="utf-8")

	follow_trace(tmp_path, poll_seconds=0.01)

	assert capsys.readouterr().out.splitlines() == [
		'          out    {"type":"system","subtype":"init"}',
		"          out    plain",
	]
