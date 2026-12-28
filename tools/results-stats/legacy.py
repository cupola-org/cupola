"""Reads the records of old AEBench runs in the shape that results_stats reads.

results_stats imports this module only for --legacy. An AEBench run writes result.jsonl and
oracle_result.json as Cupola does, and case_result.json in place of task_result.json. Its agent,
model and AEBench commit are in metadata.json, or in the key=value lines of run_meta.txt, or in the
meta of record.json. Its oracle phases hold no checks, so the failed checks come from the lines that
record.json lists.
"""

import re

from results_stats import json_file, run_records

# AEBench logs a failed check as ERROR:oracle.env_setup:[env_setup] dotnet_version: FAILED: ...
FAILED_CHECK = re.compile(r"\[(\w+)\] (\S+): FAILED")


def key_values(path):
	"""Returns the key=value lines of a file as a dict, or an empty dict."""
	try:
		lines = path.read_text(encoding="utf-8").splitlines()
	except OSError:
		return {}
	return dict(line.split("=", 1) for line in lines if "=" in line)


def run_metadata(run_dir):
	"""Returns the agent, model, task and AEBench commit of a run, as run_metadata.json names them.

	The start time is left out, so the run column stays the start time in result.jsonl, which
	trajectory_stats prints.
	"""
	metadata = json_file(run_dir / "metadata.json")
	if metadata:
		return {
			"agent": metadata.get("agent"),
			"model": metadata.get("model"),
			"task": metadata.get("case_id"),
			"framework": {"commit": metadata.get("aebench_commit")},
		}
	meta = key_values(run_dir / "run_meta.txt") or json_file(run_dir / "record.json").get("meta")
	meta = {key: str(value).strip() for key, value in (meta or {}).items()}
	# A run from a jj change names the commit below the change, so its files differ from that commit.
	commit = meta.get("aebench_commit") or meta.get("aebench_main") or meta.get("jj_parent")
	modified = (
		meta.get("aebench_dirty", "0") != "0"
		or meta.get("dirty_files", "0") != "0"
		or bool(meta.get("jj_change"))
	)
	return {
		"agent": meta.get("agent"),
		"model": meta.get("model"),
		"task": meta.get("case"),
		"framework": {"commit": commit, "modified": modified},
	}


def with_failed_checks(oracle, record):
	"""Returns the oracle result with the failed checks of record.json added to its phases.

	An oracle result whose phases list checks, or a run without record.json, is returned as it is.
	"""
	logged = (record.get("oracle") or {}).get("failed_checks")
	phases = oracle.get("phases") or []
	if not isinstance(logged, list) or any("checks" in phase for phase in phases):
		return oracle
	matches = [FAILED_CHECK.search(str(line)) for line in logged]
	failed = [(match[1], match[2]) for match in matches if match]
	return {
		**oracle,
		"phases": [
			{
				**phase,
				"checks": [
					{"name": name, "status": "failed"}
					for phase_name, name in failed
					if phase_name == phase.get("phase")
				],
			}
			for phase in phases
		],
	}


def records(run_dir):
	"""Returns the records of a run as results_stats.run_records does, with AEBench files added.

	Each AEBench file fills only a record that Cupola's files leave empty, so a Cupola run reads
	the same as without --legacy.
	"""
	cupola = run_records(run_dir)
	task_result = cupola["task_result"] or json_file(run_dir / "case_result.json")
	oracle = cupola["oracle_result"] or task_result.get("oracle_result") or {}
	return {
		**cupola,
		"metadata": cupola["metadata"] or run_metadata(run_dir),
		"task_result": task_result,
		"oracle_result": with_failed_checks(oracle, json_file(run_dir / "record.json")),
	}
