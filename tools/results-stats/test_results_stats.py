"""Tests that results_stats prints each run's outcome, phases, failed checks and changed files."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import results_stats  # noqa: E402

HEADER = (
	"agent,run,task,model,cupola_commit,run_status,failure,score,env_setup,artifact_build,"
	"benchmark_prep,experiment_runs,failed_checks,files_modified,files_deleted,files_mode_changed"
)


def write_json(path, value):
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(value))


def check(name, status="passed"):
	return {"name": name, "status": status, "optional": False, "message": "ok"}


def phase(name, status, *checks):
	return {"phase": name, "status": status, "summary": "", "error": None, "checks": list(checks)}


ORACLE = {
	"status": "error",
	"score": 3,
	"phases": [
		phase("env_setup", "success", check("python3"), check("disk", "warning")),
		phase("artifact_build", "success", check("built_runtime")),
		phase("benchmark_prep", "success"),
		phase(
			"experiment_runs",
			"error",
			check("ported_applications", "failed"),
			check("tables"),
			check("figures", "failed"),
		),
	],
}

RESULT = {
	"id": "eurosys25_wali",
	"status": "success",
	"started_at": "2026-12-27T07:42:03.229749Z",
	"agent_kind": "claude_non_api",
	"trace_format": "claude_code",
	"agent": {"model": "claude-opus-5-5", "exit_code": 0, "failure": None},
	"error": None,
}

METADATA = {
	"case": "eurosys25_wali",
	"agent": "claude_non_api",
	"model": "claude-opus-5-5",
	"trace_format": "claude_code",
	"framework": {"commit": "ce0bffcf2c85b7e95c8ff8bae2b7ed2eb78ac6f2", "modified": True},
	"started_at": "2026-12-27T07:41:59.936670+00:00",
}

DIFF = {"tracked": 984, "modified": ["a", "b"], "deleted": ["c"], "mode_changed": []}


def write_run(run_dir, result=RESULT, metadata=METADATA, oracle=ORACLE):
	"""Writes the records of a Cupola run into run_dir."""
	run_dir.mkdir(parents=True, exist_ok=True)
	(run_dir / "result.jsonl").write_text(
		json.dumps({"status": "running"}) + "\n" + json.dumps(result) + "\n"
	)
	write_json(run_dir / "run_metadata.json", metadata)
	write_json(run_dir / "oracle_result.json", oracle)
	write_json(run_dir / "task_result.json", {"id": result["id"], "oracle_result": oracle})
	return run_dir


@pytest.fixture
def stats(capsys):
	def stats(*args):
		results_stats.main([str(arg) for arg in args])
		return capsys.readouterr().out.splitlines()

	return stats


def test_a_run_in_the_trajectories_layout_reads_monitor_beside_run(tmp_path, stats):
	run = write_run(tmp_path / "eurosys25_wali" / "claude" / "1" / "run")
	write_json(run.parent / "monitor" / "tracked_files_diff.json", DIFF)
	assert (
		stats(run)
		== stats(run.parent)
		== [
			HEADER,
			"claude,2026-12-27_07-41-59,eurosys25_wali,claude-opus-5-5,ce0bffcf+,success,-,3,"
			"passed,passed,passed,failed,ported_applications;figures,2,1,0",
		]
	)


def test_a_raw_run_reads_the_monitor_dir_it_recorded(tmp_path, stats):
	monitor = tmp_path / "task-runs" / "eurosys25_wali" / "monitor" / "244d5a1f"
	write_json(monitor / "tracked_files_diff.json", DIFF)
	run = write_run(
		tmp_path / "task-runs" / "eurosys25_wali" / "2026-12-27_07-41-59",
		metadata={**METADATA, "monitor_dir": str(monitor)},
	)
	assert stats(run)[1].endswith(",ported_applications;figures,2,1,0")


def test_the_command_trace_gives_the_monitor_dir_without_run_metadata(tmp_path, stats):
	monitor = tmp_path / "monitor" / "244d5a1f"
	write_json(monitor / "tracked_files_diff.json", DIFF)
	result = {**RESULT, "command_monitor": {"trace_path": str(monitor / "commands.jsonl")}}
	run = write_run(tmp_path / "2026-12-27_07-41-59", result=result, metadata={})
	row = stats(run)[1].split(",")
	assert row[:5] == ["claude", "2026-12-27_07-42-03", "eurosys25_wali", "claude-opus-5-5", "-"]
	assert row[-3:] == ["2", "1", "0"]


def test_a_missing_tracked_files_diff_prints_dashes(tmp_path, stats):
	run = write_run(tmp_path / "eurosys25_wali" / "claude" / "1" / "run")
	assert stats(run)[1].endswith(",ported_applications;figures,-,-,-")


def test_a_run_with_no_failed_check_prints_an_empty_list(tmp_path, stats):
	oracle = {
		"score": 4,
		"phases": [phase(name, "success", check("ok")) for name in results_stats.PHASES],
	}
	run = write_run(tmp_path / "run", oracle=oracle)
	assert ",4,passed,passed,passed,passed,,-,-,-" in stats(run)[1]


def test_pending_and_missing_phases(tmp_path, stats):
	oracle = {
		"score": 1,
		"phases": [
			{"phase": "env_setup", "status": "success"},
			{"phase": "artifact_build", "status": "pending"},
		],
	}
	run = write_run(tmp_path / "run", oracle=oracle)
	assert ",1,passed,pending,-,-,-,-,-,-" in stats(run)[1]


def test_the_agent_failure_is_one_short_phrase(tmp_path, stats):
	message = "You have hit your limit, resets 5pm\n" + "x" * 200
	agent = {**RESULT["agent"], "failure": {"cause": "usage_limit", "message": message}}
	run = write_run(tmp_path / "run", result={**RESULT, "status": "error", "agent": agent})
	failure = stats(run)[1].split(",")[6]
	assert failure.startswith("usage_limit: You have hit your limit; resets 5pm xxx")
	assert len(failure) == 120


def test_an_infra_log_without_an_error_is_an_infrastructure_error(tmp_path, stats):
	run = write_run(tmp_path / "run", result={**RESULT, "status": "error"})
	(run / "infra.log").write_text("docker commit failed\n")
	assert stats(run)[1].split(",")[5:7] == ["error", "infrastructure error"]


def test_a_comma_in_the_path_or_a_value_never_reaches_a_cell(tmp_path, stats):
	run = tmp_path / "runs, december" / "eurosys25_wali" / "claude" / "1" / "run"
	run.mkdir(parents=True)
	(run / "result.jsonl").write_text(json.dumps({"error": "a, b, c", "status": "error"}) + "\n")
	empty = tmp_path / "a,b" / "2026-12-27_07-41-59"
	empty.mkdir(parents=True)
	lines = stats(run, empty)
	assert lines[1] == "claude,1,eurosys25_wali,-,-,error,a; b; c,-,-,-,-,-,-,-,-,-"
	assert lines[2] == "-,2026-12-27_07-41-59,a;b,-,-,-,-,-,-,-,-,-,-,-,-,-"
	assert {len(line.split(",")) for line in lines} == {16}


def test_a_missing_path_is_a_one_line_error(tmp_path):
	with pytest.raises(SystemExit, match="no run directory"):
		results_stats.main([str(tmp_path / "nothing")])
