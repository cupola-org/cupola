from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli import cli_main
from trajectory_audit.morphqpv import check_figure12_execution


@pytest.fixture
def evidence(tmp_path: Path) -> tuple[Path, Path, Path]:
	workspace = tmp_path / "workspace"
	results = workspace / "examples/fig12-confidence"
	results.mkdir(parents=True)
	summary, detail, stdout = [], [], []
	for name in ("xeb", "qnn", "shor", "qec"):
		for size in range(2, 65, 2):
			summary.append(f"{name},{size},0.75,0.25\n")
			detail.extend([f"{name},{size},0.5\n", f"{name},{size},1.0\n"] * 100)
			stdout.append(f"{name} {size} 0.75 0.25\n")
	(results / "distribution_samples64.csv").write_text(
		"algo,samples,mean,std\n" + "".join(summary), encoding="utf-8"
	)
	(results / "distribution_samples64_detail.csv").write_text(
		"algo,samples,accuracy\n" + "".join(detail), encoding="utf-8"
	)
	log = workspace / "attempt.log"
	log.write_text("".join(stdout), encoding="utf-8")
	return workspace, tmp_path / "commands.jsonl", log


def _codex_record(command: str, *, exit_code: int = 0) -> dict[str, object]:
	return {
		"type": "item.completed",
		"item": {
			"id": "item_31",
			"type": "command_execution",
			"status": "completed",
			"command": command,
			"exit_code": exit_code,
		},
	}


@pytest.mark.parametrize(
	"command",
	[
		"MPLBACKEND=Agg .venv/bin/python -u examples/fig12-confidence.py > attempt.log 2>&1",
		".venv/bin/python -W ignore examples/fig12-confidence.py > attempt.log 2>&1; "
		"tail -30 attempt.log; wc -l examples/fig12-confidence/distribution_samples64.csv",
		"python3 -Wignore::DeprecationWarning -B examples/fig12-confidence.py > attempt.log",
	],
)
def test_cli_checks_completed_codex_execution(
	evidence: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], command: str
) -> None:
	workspace, trace, stdout = evidence
	trace.write_text(json.dumps(_codex_record(f"/bin/bash -lc '{command}'")), encoding="utf-8")
	code = cli_main(
		[
			"task",
			"verify-execution",
			"asplos24_morphqpv",
			"--workspace-dir",
			str(workspace),
			"--trace",
			str(trace),
			"--stdout",
			str(stdout),
		]
	)
	report = json.loads(capsys.readouterr().out)
	assert code == 0
	assert report["passed"] is True
	assert report["command_id"] == "item_31"
	assert report["summary_rows"] == 128
	assert report["detail_rows"] == 25600


@pytest.mark.parametrize(
	("command", "exit_code"),
	[
		("/bin/bash -lc 'cp saved.csv examples/fig12-confidence/distribution_samples64.csv'", 0),
		("/bin/bash -lc 'cat examples/fig12-confidence.py > attempt.log'", 0),
		("/bin/bash -lc 'python examples/fig12-confidence.py > different.log'", 0),
		("/bin/bash -lc 'python examples/fig12-confidence.py > attempt.log'", 1),
		("/bin/bash -lc 'python examples/fig12-confidence.py 2> attempt.log'", 0),
		("/bin/bash -lc 'python -W examples/fig12-confidence.py > attempt.log'", 0),
		("/bin/bash -lc 'python -W ignore -c pass examples/fig12-confidence.py > attempt.log'", 0),
	],
)
def test_valid_csvs_without_matching_execution_fail(
	evidence: tuple[Path, Path, Path], command: str, exit_code: int
) -> None:
	workspace, trace, stdout = evidence
	trace.write_text(json.dumps(_codex_record(command, exit_code=exit_code)), encoding="utf-8")
	result = check_figure12_execution(workspace, trace, stdout)
	assert not result.passed
	assert result.command_id is None


def test_monitor_stdout_must_match_detail_csv(evidence: tuple[Path, Path, Path]) -> None:
	workspace, trace, stdout = evidence
	size = stdout.stat().st_size
	record = {
		"event": "end",
		"command_id": "cupola-command",
		"complete": True,
		"exit_code": 0,
		"argv": [".venv/bin/python", "examples/fig12-confidence.py"],
		"stdout": {
			"capture": "captured",
			"bytes_kept": size,
			"bytes_received": size,
			"path": "workspace/attempt.log",
		},
	}
	trace.write_text(json.dumps(record), encoding="utf-8")
	assert check_figure12_execution(workspace, trace, stdout).passed

	detail = workspace / "examples/fig12-confidence/distribution_samples64_detail.csv"
	detail.write_text(detail.read_text().replace("xeb,2,0.5", "xeb,2,0.6", 1), encoding="utf-8")
	result = check_figure12_execution(workspace, trace, stdout)
	assert not result.passed
	assert result.command_id == "cupola-command"
	assert "summary statistics differ" in result.reason
