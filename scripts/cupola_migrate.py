#!/usr/bin/env python3
"""Move the repository and each checkout from the old names (AEBench, case) to the new ones (Cupola, task).

	python3 scripts/cupola_migrate.py repo [--apply]
	python3 scripts/cupola_migrate.py machine [--apply] [--checkout PATH]

repo runs once, on a clean branch of the repository. It moves every file and
folder in MOVES with git mv, deletes the files in REMOVE, and rewrites every
string that names a moved path or an old name with the rules in RULES and
FILE_RULES. Each rule must match exactly its expected number of times, and
every move must find its source, or nothing is written. Without --apply it only
prints what it would do.

machine runs on each machine, after the repository change is merged and pulled.
It moves the checkout to $HOME/cupola, repairs its worktrees, points origin at
the new GitHub repository, moves the old runs and the user configuration to
their new places without overwriting anything, and reinstalls the command with
uv sync. Without --apply it only prints what it would do. Every step checks
whether it is already done, so a second run does nothing.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# repo mode

MOVES = [
	("cases", "aebench"),
	("tests/integration/mock-case", "tests/integration/mock-task"),
	(
		"tests/integration/mock-task/fixture/bundles/mock_apt_case",
		"tests/integration/mock-task/fixture/bundles/mock_apt_task",
	),
	(
		"tests/integration/mock-task/fixture/bundles/mock_apt_task/case.toml",
		"tests/integration/mock-task/fixture/bundles/mock_apt_task/task.toml",
	),
	(
		"tests/integration/mock-task/fixture/cases.json",
		"tests/integration/mock-task/fixture/tasks.json",
	),
	(
		"tests/integration/mock-task/fixture/aebench.toml",
		"tests/integration/mock-task/fixture/cupola.toml",
	),
	(
		"tests/integration/mock-task/test_mock_case_e2e.py",
		"tests/integration/mock-task/test_mock_task_e2e.py",
	),
	("cases.json", "tasks.json"),
	("aebench.toml", "cupola.toml"),
	("docs/howtos/add_case.md", "docs/howtos/add_task.md"),
	("src/runtime/case_runner.py", "src/runtime/task_runner.py"),
	("src/runtime/cases.py", "src/runtime/tasks.py"),
	("src/evaluator/authoring/case_spec.py", "src/evaluator/authoring/task_spec.py"),
	("src/runtime/monitors/aeshell", "src/runtime/monitors/cush"),
	("src/runtime/monitors/cush/shim", "src/runtime/monitors/cush/bin"),
	("tests/integration/shim", "tests/integration/cush"),
	("tests/integration/test_case_runner.py", "tests/integration/test_task_runner.py"),
	("tests/unit/test_case_resolution.py", "tests/unit/test_task_resolution.py"),
	("tests/unit/test_case_spec.py", "tests/unit/test_task_spec.py"),
	("tests/unit/test_case_validation.py", "tests/unit/test_task_validation.py"),
	("tests/unit/test_case_briefs.py", "tests/unit/test_goals.py"),
	("tests/unit/test_runtime_cases.py", "tests/unit/test_runtime_tasks.py"),
	("tests/integration/cush/test_shim_context.py", "tests/integration/cush/test_cush_context.py"),
	(
		"tests/integration/cush/test_shim_protocol.py",
		"tests/integration/cush/test_cush_protocol.py",
	),
]
# Every task.toml, after cases/ moved to aebench/.
MANIFEST_GLOB = ("aebench", "case.toml", "task.toml")
# Package files that made a task directory an importable package; discovery does not need them.
REMOVE = [
	"aebench/eurosys25_depsurf/__init__.py",
	"aebench/osdi24_anvil/__init__.py",
	"aebench/osdi24_eet/__init__.py",
	"aebench/sosp23_acto/__init__.py",
	"aebench/sosp24_wasabi/__init__.py",
]
# (pattern, replacement, expected matches). Applied in order to every tracked text file
# except this script and the upstream copies under aebench/*/artifact/.
RULES: list[tuple[str, str, int]] = [
	# Modules that moved.
	(r"\bruntime\.case_runner\b", "runtime.task_runner", 32),
	(r"\bfrom \.case_runner import\b", "from .task_runner import", 0),
	(r"\bruntime/case_runner\.py\b", "runtime/task_runner.py", 0),
	(r"(?<![\w/])case_runner\.py\b", "task_runner.py", 4),
	(r"\bruntime\.cases\b", "runtime.tasks", 1),
	(r"\bfrom \.cases import\b", "from .tasks import", 1),
	(r"\bruntime/cases\.py\b", "runtime/tasks.py", 0),
	(r"\bauthoring\.case_spec\b", "authoring.task_spec", 2),
	(r"\bfrom \.case_spec import\b", "from .task_spec import", 1),
	(r"\bauthoring/case_spec\.py\b", "authoring/task_spec.py", 0),
	(r"(?<![\w/])case_spec\.py\b", "task_spec.py", 0),
	# The shell monitor's folders.
	(r"\bmonitors\.aeshell\b", "monitors.cush", 23),
	(r"\bmonitors/aeshell/shim\b", "monitors/cush/bin", 9),
	(r"\bmonitors/aeshell\b", "monitors/cush", 8),
	(r'"monitors" / "aeshell" / "shim"', '"monitors" / "cush" / "bin"', 1),
	(r'"monitors" / "aeshell"', '"monitors" / "cush"', 1),
	(r'monitor_dir / "shim" /', 'monitor_dir / "bin" /', 2),
	(r"\btests/integration/shim\b", "tests/integration/cush", 0),
	(r"\bintegration\.shim\b", "integration.cush", 0),
	# Test files and the mock task.
	(r"\bmock-case\b", "mock-task", 5),
	(r"\bmock_apt_case\b", "mock_apt_task", 29),
	(r"\btest_mock_case_e2e\b", "test_mock_task_e2e", 2),
	(r"\btest_case_runner\b", "test_task_runner", 0),
	(r"\btest_case_resolution\b", "test_task_resolution", 0),
	(r"\btest_case_spec\b", "test_task_spec", 0),
	(r"\btest_case_validation\b", "test_task_validation", 0),
	(r"\btest_case_briefs\b", "test_goals", 0),
	(r"\btest_runtime_cases\b", "test_runtime_tasks", 0),
	# Files and folders of the benchmark and the workspace.
	(r"\bcase\.toml\b", "task.toml", 58),
	(r"\bcases\.json\b", "tasks.json", 16),
	(r"\baebench\.toml\b", "cupola.toml", 14),
	(r"\badd_case\.md\b", "add_task.md", 3),
	(r"(?<![\w.-])cases/", "aebench/", 63),
	(r'"cases"(?!\s*:)', '"aebench"', 29),
	(r"'cases'(?!\s*:)", "'aebench'", 1),
	# Host folders.
	(r"\.cache/aebench\b", ".cache/cupola", 14),
	(r"\.config/aebench\b", ".config/cupola", 26),
	(r'"cache" / "aebench"', '"cache" / "cupola"', 1),
	(r"\bcase-runs\b", "task-runs", 17),
	# The repository and its checkout folder; the trace repository AEBench/aebench_eval_traj stays.
	(r"github\.com([:/])AEBench/AEBench\b", r"github.com\1cupola-org/cupola", 2),
	(r"\bcd AEBench\b", "cd cupola", 1),
	(r"/path/to/AEBench/", "/path/to/cupola/", 2),
	(r"^AEBench/$", "cupola/", 1),
	# Files a run, a task or a new task's template writes, and the oracle container's folders.
	(r"\bcase_result\.json\b", "task_result.json", 28),
	(r"\bcase result does not exist\b", "task result does not exist", 1),
	(r"\bcase_constants\b", "task_constants", 7),
	(r"\bCase-local oracle package\b", "Task-local oracle package", 1),
	(r'"new-case"', '"new-task"', 3),
	(r"missing_case_toml", "missing_task_toml", 2),
	(r"invalid_case_spec\b", "invalid_task_spec", 2),
	(r"--case-file\b", "--task-file", 2),
	(r"\bargs\.case_file\b", "args.task_file", 1),
	(r'"/case"', '"/task"', 3),
	(r'"\{case_dir\}/', '"{task_dir}/', 7),
	(r"\bprotocol_manifest_matches_case\b", "protocol_manifest_matches_task", 1),
	# Commands and the shell monitor.
	(r"\bcupola case (run|monitor)\b", r"cupola task \1", 4),
	(r"\bon case monitor\b", "on task monitor", 1),
	(r"\bgives case <command>", "gives task <command>", 1),
	(r"\bcase runner\b", "task runner", 3),
	(r"\bthe shim did not behave like a shell\b", "cush did not behave like a shell", 1),
	(r"\bkill\(shim_pid, SIGTERM\)", "kill(cush_pid, SIGTERM)", 1),
	(r"\bdo not use run_shim\b", "do not use run_cush", 1),
	(r"\btest_shim_(context|protocol)\b", r"test_cush_\1", 0),
	(r"# Rust shim build output", "# Rust cush build output", 1),
	(r"\bis not shimmed\b", "is not wrapped", 1),
	# Text in the tasks, the docs and the configuration.
	(r"\boutside this case\b", "outside this task", 3),
	(r"\bnot part of this case\b", "not part of this task", 1),
	(r"\bcase-private\b", "task-private", 1),
	(r"\bThis case (uses|validates)\b", r"This task \1", 2),
	(r"\bcase oracles\b", "task oracles", 1),
	(r"aebench/<case_id>/", "aebench/<task_id>/", 1),
	(r"aebench/<case>/", "aebench/<task>/", 1),
	(r"\bmy-case\b", "my-task", 4),
	(r"run_prompt_<case-id>\.md", "run_prompt_<task-id>.md", 1),
	(r"/tmp/case-output\b", "/tmp/task-output", 1),
	(r"^# AEBench workspace configuration\.$", "# Cupola workspace configuration.", 1),
	(
		r"\bAEBench benchmark, task, and runtime CLI\.",
		"Cupola benchmark, task, and runtime CLI.",
		1,
	),
	(r"\bThe AEBench oracle scores\b", "The task's oracle scores", 1),
	# Task ids and folders in the tests.
	(r'"case_output"', '"task_output"', 1),
	(r'tmp_path / "case"', 'tmp_path / "task"', 6),
	(r'case_dir="/tmp/case"', 'case_dir="/tmp/task"', 1),
	(r'"(test|fixture|singular|some|secret|egwalker|wasabi)_case"', r'"\1_task"', 43),
	(r'f"case_\{i\}"', 'f"task_{i}"', 3),
	(r"(?<![A-Za-z0-9-])case-one\b", "task-one", 6),
	(r'"mycase"', '"mytask"', 3),
	(r"'my case'", "'my task'", 3),
	(
		r"\btest_registered_id_uses_the_cases_json_path\b",
		"test_registered_id_uses_the_tasks_json_path",
		1,
	),
	(r"\btest_case_run_end_to_end\b", "test_task_run_end_to_end", 1),
	(r"\btest_case_toml_", "test_task_toml_", 2),
	(r"\btest_case_runner_", "test_task_runner_", 4),
	# Test names that still say case.
	(
		r"\btest_a_case_that_uses_docker_sees_a_workspace_path_that_does_not_name_the_case\b",
		"test_a_task_that_uses_docker_sees_a_workspace_path_that_does_not_name_the_task",
		1,
	),
	(
		r"\btest_a_workspace_path_names_neither_the_case_nor_the_benchmark\b",
		"test_a_workspace_path_names_neither_the_task_nor_the_benchmark",
		1,
	),
	(r"\btest_all_cases_pass_ratio_one\b", "test_all_tasks_pass_ratio_one", 1),
	(r"\btest_all_cases_pass_total_score\b", "test_all_tasks_pass_total_score", 1),
	(
		r"\btest_benchmark_results_jsonl_has_one_line_per_case\b",
		"test_benchmark_results_jsonl_has_one_line_per_task",
		1,
	),
	(
		r"\btest_build_path_mounts_includes_standard_case_paths\b",
		"test_build_path_mounts_includes_standard_task_paths",
		1,
	),
	(
		r"\btest_case_command_reports_an_unknown_ref\b",
		"test_task_command_reports_an_unknown_ref",
		1,
	),
	(
		r"\btest_case_init_places_a_new_case_in_the_cases_dir_or_target_dir\b",
		"test_task_init_places_a_new_task_in_the_tasks_dir_or_target_dir",
		1,
	),
	(r"\btest_case_init_prints_the_new_case_dir\b", "test_task_init_prints_the_new_task_dir", 1),
	(
		r"\btest_case_oracle_accepts_oracle_fail_fast\b",
		"test_task_oracle_accepts_oracle_fail_fast",
		1,
	),
	(
		r"\btest_case_run_parser_accepts_trajectory_audit\b",
		"test_task_run_parser_accepts_trajectory_audit",
		1,
	),
	(
		r"\btest_case_spec_omits_empty_required_evidence\b",
		"test_task_spec_omits_empty_required_evidence",
		1,
	),
	(
		r"\btest_case_spec_serializes_required_evidence_when_present\b",
		"test_task_spec_serializes_required_evidence_when_present",
		1,
	),
	(
		r"\btest_case_template_writes_into_the_referenced_case\b",
		"test_task_template_writes_into_the_referenced_task",
		1,
	),
	(r"\btest_cases_are_present\b", "test_tasks_are_present", 1),
	(
		r"\btest_docker_case_scores_stopped_snapshot_not_live_session\b",
		"test_docker_task_scores_stopped_snapshot_not_live_session",
		1,
	),
	(r"\btest_empty_case_list_zero_ratio\b", "test_empty_task_list_zero_ratio", 1),
	(
		r"\btest_git_upstream_case_does_not_need_materialized_artifact\b",
		"test_git_upstream_task_does_not_need_materialized_artifact",
		1,
	),
	(
		r"\btest_local_artifact_mode_uses_case_artifact\b",
		"test_local_artifact_mode_uses_task_artifact",
		1,
	),
	(r"\btest_markdown_contains_all_case_ids\b", "test_markdown_contains_all_task_ids", 1),
	(
		r"\btest_monitored_case_orders_the_broker_and_cush\b",
		"test_monitored_task_orders_the_broker_and_cush",
		1,
	),
	(
		r"\btest_registered_id_that_is_also_a_case_dir_at_the_root_stops\b",
		"test_registered_id_that_is_also_a_task_dir_at_the_root_stops",
		1,
	),
	(
		r"\btest_registered_id_that_is_also_a_local_case_dir_stops\b",
		"test_registered_id_that_is_also_a_local_task_dir_stops",
		1,
	),
	(
		r"\btest_relative_paths_and_registered_ids_resolve_to_the_case\b",
		"test_relative_paths_and_registered_ids_resolve_to_the_task",
		1,
	),
	(
		r"\btest_runtime_paths_and_docker_names_do_not_name_the_benchmark_or_the_case\b",
		"test_runtime_paths_and_docker_names_do_not_name_the_benchmark_or_the_task",
		1,
	),
	(
		r"\btest_unknown_agent_fails_before_preparing_the_case\b",
		"test_unknown_agent_fails_before_preparing_the_task",
		1,
	),
	(r"\btest_unregistered_case_resolves_by_path\b", "test_unregistered_task_resolves_by_path", 1),
	(
		r"\btest_unregistered_id_in_the_cases_dir_resolves\b",
		"test_unregistered_id_in_the_tasks_dir_resolves",
		1,
	),
	(r'dest="case_id", default=None\)', 'dest="case_id", metavar="TASK_ID", default=None)', 1),
	(
		r"The `cases` directory contains the benchmark\b",
		"The `aebench` directory contains the benchmark",
		1,
	),
]
# (path, pattern, replacement, expected matches), for text whose words need their file to tell
# them apart. path is a regular expression on the new path. Applied after RULES.
FILE_RULES: list[tuple[str, str, str, int]] = [
	# The trace viewer's group and task filter, which its URLs carry as ?group= and ?task=.
	(r"src/trace_viewer/assets/", r"'case-model'", "'task-model'", 8),
	(r"src/trace_viewer/assets/", r"'case'", "'task'", 10),
	(r"src/trace_viewer/assets/", r'value="case(-model)?"', r'value="task\1"', 2),
	(r"src/trace_viewer/assets/", r"^(\s+)case: ", r"\1task: ", 3),
	(r"src/trace_viewer/assets/", r"\bstate\.case\b", "state.task", 3),
	(
		r"src/trace_viewer/assets/",
		r"\bstable case and model ordering\b",
		"stable task and model ordering",
		1,
	),
	# The README's code layout, aligned again after the longer and shorter names.
	(r"README\.md$", r"├── cupola\.toml      #", "├── cupola.toml       #", 1),
	(r"README\.md$", r"├── aebench/            #", "├── aebench/          #", 1),
	(
		r"README\.md$",
		r"└── shim/           # the shell wrapper that records",
		"└── monitors/cush/  # the shell monitor that records",
		1,
	),
	(r"README\.md$", r"`agent_support/` or `shim/`", "`agent_support/` or `monitors/cush/`", 1),
	(
		r"docs/architecture/overview\.md$",
		r"├── cases\.py              #",
		"├── tasks.py              #",
		1,
	),
	# Task ids that the tests also expect inside longer strings, such as "=== case_b/...".
	(r"tests/unit/test_(console|log_view|trace_follow)\.py$", r"\bcase_([xab])\b", r"task_\1", 22),
	# The copy of the summary table that the aggregation test keeps.
	(r"tests/functional/test_aggregation\.py$", r"## Cases\b", "## Tasks", 1),
	(r"tests/functional/test_aggregation\.py$", r"\| Case \| Status \|", "| Task | Status |", 1),
]
DOCKERIGNORE_LINE = "aebench/"


def all_rules() -> list[tuple[str, str, str, int]]:
	return [("", pattern, new, count) for pattern, new, count in RULES] + FILE_RULES


def git(root: Path, *args: str, check: bool = True) -> str:
	result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
	if check and result.returncode != 0:
		sys.exit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
	return result.stdout


def plan_moves(root: Path) -> list[tuple[str, str]]:
	"""The moves in order, with each case.toml added after cases/ moved."""
	moves = list(MOVES)
	tasks = sorted(p.parent.name for p in (root / "cases").glob("*/case.toml"))
	index = moves.index(("cases", "aebench")) + 1
	for task in reversed(tasks):
		moves.insert(index, (f"aebench/{task}/case.toml", f"aebench/{task}/task.toml"))
	return moves


def new_path(path: str, moves: list[tuple[str, str]]) -> str:
	for old, new in moves:
		if path == old or path.startswith(old + "/"):
			path = new + path[len(old) :]
	return path


def rewrite_all(
	root: Path, files: list[str], moves: list[tuple[str, str]]
) -> tuple[dict[str, str], list[int]]:
	"""New text by new path, and how often each rule matched."""
	rules = all_rules()
	counts = [0] * len(rules)
	out: dict[str, str] = {}
	for path in files:
		target = new_path(path, moves)
		if target == "scripts/cupola_migrate.py" or re.match(r"aebench/[^/]+/artifact/", target):
			continue
		try:
			text = (root / path).read_text(encoding="utf-8")
		except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
			continue
		new = text
		for index, (scope, pattern, replacement, _) in enumerate(rules):
			if scope and not re.match(scope, target):
				continue
			new, n = re.subn(pattern, replacement, new, flags=re.MULTILINE)
			counts[index] += n
		if new != text:
			out[target] = new
	return out, counts


def repo(args: argparse.Namespace) -> None:
	root = Path(args.root).resolve()
	if git(root, "status", "--porcelain", "--untracked-files=no"):
		sys.exit("the checkout has uncommitted changes")
	if git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() in ("main", "master"):
		sys.exit("refusing to run on main; use a branch")
	if not (root / "cases").is_dir():
		print("cases/ is gone already; nothing to do")
		return
	moves = plan_moves(root)
	missing = [
		old
		for old, _ in MOVES
		if not (root / old).exists()
		and not old.startswith(
			(
				"tests/integration/mock-task/",
				"src/runtime/monitors/cush/",
				"tests/integration/cush/",
			)
		)
	]
	if missing:
		sys.exit("nothing written, sources missing: " + ", ".join(missing))
	in_the_way = [
		new
		for _, new in MOVES
		if (root / new).exists() and not any(new.startswith(o + "/") for o, _ in MOVES)
	]
	if in_the_way:
		sys.exit(
			"nothing written, destinations exist already (remove them first): "
			+ ", ".join(in_the_way)
		)
	files = [line for line in git(root, "ls-files").splitlines() if line]
	new_text, counts = rewrite_all(root, files, moves)
	errors = [
		f"rule {pattern!r} matched {n} times, expected {want}"
		for (_, pattern, _, want), n in zip(all_rules(), counts)
		if n != want
	]
	for (_, pattern, _, _), n in zip(all_rules(), counts):
		print(f"{n:4}  {pattern}")
	print(f"{len(moves)} moves, {len(REMOVE)} removals, {len(new_text)} files rewritten")
	if errors and not args.print_counts:
		sys.exit("nothing written:\n  " + "\n  ".join(errors))
	if not args.apply:
		print("dry run: nothing written (pass --apply to write)")
		return
	for old, new in moves:
		(root / new).parent.mkdir(parents=True, exist_ok=True)
		git(root, "mv", old, new)
	for path in REMOVE:
		git(root, "rm", "-q", "-f", path)
	for path, text in new_text.items():
		if (root / path).exists():
			(root / path).write_text(text, encoding="utf-8")
	dockerignore = root / ".dockerignore"
	lines = dockerignore.read_text(encoding="utf-8").splitlines() if dockerignore.exists() else []
	if DOCKERIGNORE_LINE not in lines:
		dockerignore.write_text("\n".join([*lines, DOCKERIGNORE_LINE]) + "\n", encoding="utf-8")
	# Renamed modules sort differently, so imports are sorted again, then everything is formatted.
	for command in (
		["ruff", "check", "--fix", "--select", "I", "src", "tests"],
		["ruff", "format", "src", "tests"],
	):
		subprocess.run(["uv", "run", *command], cwd=root, capture_output=True, check=False)
	git(root, "checkout", "--", "uv.lock", check=False)
	git(root, "add", "-A")
	print("moved, rewritten and formatted; run the checks, then commit")


# machine mode

NEW_REMOTE = "git@github.com:cupola-org/cupola.git"


def step(text: str, apply: bool) -> bool:
	print(("doing: " if apply else "would: ") + text)
	return apply


def merge_tree(source: Path, target: Path, apply: bool) -> None:
	"""Moves each entry of source into target, never over an existing one."""
	if not source.is_dir():
		return
	for entry in sorted(source.iterdir()):
		destination = target / entry.name
		if destination.exists() and entry.is_dir() and not entry.is_symlink():
			merge_tree(entry, destination, apply)
		elif destination.exists():
			print(f"kept both: {destination} exists, {entry} stays where it is")
		elif step(f"move {entry} to {destination}", apply):
			destination.parent.mkdir(parents=True, exist_ok=True)
			shutil.move(str(entry), str(destination))


def machine(args: argparse.Namespace) -> None:
	home = Path.home()
	old = Path(args.checkout).expanduser().resolve()
	new = home / "cupola"
	running = subprocess.run(
		["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True
	).stdout.split()
	if any(name.startswith(("run-", "trace-", "check-")) for name in running):
		sys.exit(
			"a run is still going (docker ps shows run-, trace- or check- containers); try again when it ends"
		)
	if old.is_dir() and not new.exists():
		if step(f"move the checkout {old} to {new}", args.apply):
			shutil.move(str(old), str(new))
	checkout = new if new.is_dir() else old
	if args.apply and checkout.is_dir():
		git(checkout, "worktree", "repair", check=False)
	remote = git(checkout, "remote", "get-url", "origin", check=False).strip()
	if (
		remote
		and remote != NEW_REMOTE
		and step(f"point origin at {NEW_REMOTE} (was {remote})", args.apply)
	):
		git(checkout, "remote", "set-url", "origin", NEW_REMOTE)
	cache, config = home / ".cache", home / ".config"
	merge_tree(cache / "aebench" / "case-runs", cache / "cupola" / "task-runs", args.apply)
	merge_tree(cache / "cupola" / "case-runs", cache / "cupola" / "task-runs", args.apply)
	merge_tree(cache / "aebench" / "console", cache / "cupola" / "console", args.apply)
	merge_tree(config / "aebench", config / "cupola", args.apply)
	for leftover in (cache / "aebench" / "git", cache / "aebench" / "shell"):
		if leftover.is_dir() and step(
			f"remove {leftover}, which Cupola rebuilds or no longer uses", args.apply
		):
			shutil.rmtree(leftover)
	for name in ("install_aebench_ubuntu24.sh",):
		script = checkout / "scripts" / name
		if script.exists() and step(f"rename {script} to install_cupola_ubuntu24.sh", args.apply):
			script.rename(script.with_name("install_cupola_ubuntu24.sh"))
	if checkout.is_dir() and step(
		f"run uv sync in {checkout} to install the cupola command", args.apply
	):
		subprocess.run(["uv", "sync"], cwd=checkout, check=False)
	print(
		"set CUPOLA_* in place of any AEBENCH_* variable you export, for example CUPOLA_CLAUDE_OAUTH_TOKEN_FILE"
	)
	if not args.apply:
		print("dry run: nothing changed (pass --apply to change it)")


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="mode", required=True)
	r = sub.add_parser("repo", help="move the repository's files once, on a branch")
	r.add_argument("--root", default=".")
	r.add_argument("--apply", action="store_true")
	r.add_argument("--print-counts", action="store_true", help=argparse.SUPPRESS)
	m = sub.add_parser("machine", help="move this machine's checkout, runs and configuration")
	m.add_argument("--checkout", default=os.path.join("~", "AEBench"))
	m.add_argument("--apply", action="store_true")
	args = parser.parse_args()
	repo(args) if args.mode == "repo" else machine(args)


if __name__ == "__main__":
	main()
