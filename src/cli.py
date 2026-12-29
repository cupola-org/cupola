from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from config import AppState, old_variable_warnings, resolve_settings
from constants import DEFAULT_EXPECTED_OUTPUT_PATH
from evaluator.loader import load_task_spec
from evaluator.registry import TaskResolutionError, list_tasks, new_task_dir, resolve_task_ref
from log import configure_logging
from models import (
	FILE_EVENTS_MODES,
	HostDockerLeftovers,
	OracleFailureMode,
	PromptProfile,
	RunOptions,
)
from project_config import load_project_config
from runtime.agents import AgentConfigError
from runtime.oracle_runner import DirectOracleRunner
from trajectory_audit.service import DEFAULT_ESCALATION_MODEL, DEFAULT_PRIMARY_MODEL

if TYPE_CHECKING:
	from runtime.noop import NoopRow

_TASK_REF_HELP = "A task id, as cupola task list prints it, or the path of a task directory."
# Commands this checkout does not ship, with the name each message gives. The parser leaves them
# out, so --help does not list them. cli_main prints the message whatever arguments follow, and a
# longer command is matched before a shorter one.
_UNAVAILABLE = {
	("run",): "benchmark runner",
	("task", "export"): "task export",
	("task", "summarize"): "task summarize",
	("runtime", "run"): "runtime run",
	("runtime",): "runtime",
}


def _build_parser() -> argparse.ArgumentParser:
	"""Builds the parser for the cupola command and its subcommands.

	Commands this checkout does not ship are left out, see _UNAVAILABLE.
	"""
	parser = argparse.ArgumentParser(
		prog="cupola", description="Cupola benchmark, task, and runtime CLI."
	)
	sub = parser.add_subparsers(dest="command")

	init_p = _add_command(
		sub,
		"init",
		"Initialize a Cupola workspace.",
		"Create cupola.toml, tasks.json and aebench/ in a workspace when they are missing, and "
		"an empty user configuration file at ~/.config/cupola/config.toml.",
	)
	init_p.add_argument(
		"--workspace", default=None, help="Workspace directory. Default: the current directory."
	)

	task_p = _add_command(sub, "task", "Task workflows.")
	task_sub = task_p.add_subparsers(dest="task_command")

	task_run = _add_command(task_sub, "run", "Run one task.")
	_add_run_options(task_run)
	task_run.add_argument("task_ref", metavar="task", help=_TASK_REF_HELP)
	_add_save_path(task_run)

	task_monitor = _add_command(
		task_sub, "monitor", "Run one task and record every shell command the agent runs."
	)
	_add_run_options(task_monitor)
	_add_monitor_options(task_monitor)
	task_monitor.add_argument("task_ref", metavar="task", help=_TASK_REF_HELP)
	_add_save_path(task_monitor)
	task_monitor.set_defaults(monitor_commands=True)

	task_noop = _add_command(
		task_sub,
		"noop",
		"Run tasks with an agent that does nothing, to see which oracle phases pass.",
		"Run a task, or every valid task one after another, through the normal pipeline with the "
		"noop agent harness, which exits without doing any work. A phase that passes then checks "
		"something the workspace already had. Tasks that need the host Docker daemon or run on "
		"this machine run without --allow-host-docker or --allow-unsafe-local, since no agent "
		"code runs. Each run writes a normal run directory and deletes its workspace. The exit "
		"code is 1 when a run could not happen, and the scores never change it.",
	)
	task_noop.add_argument(
		"task_ref",
		metavar="task",
		nargs="?",
		default=None,
		help=_TASK_REF_HELP + " Leave it out with --all.",
	)
	task_noop.add_argument(
		"--all",
		action="store_true",
		help="Run every task that cupola task list --validate marks valid, list the invalid ones, "
		"print a table of the phases that passed and write it to noop_summary.csv.",
	)
	task_noop.add_argument(
		"--keep-image",
		action="store_true",
		help="Keep each run's saved Docker image, e.g. to rescore it. Default: delete it.",
	)

	task_init = _add_command(
		task_sub,
		"init",
		"Create a new task.",
		"Create a task directory with a starter task.toml, empty artifact/ and refs/ "
		"directories, and starter oracles. The directory must be new or empty.",
	)
	task_init.add_argument(
		"source",
		nargs="?",
		default=None,
		help="Path or URL of the artifact. Only its name is used, as the task id when --id is "
		"not given.",
	)
	task_init.add_argument("--blank", action="store_true", help="Create the task without a source.")
	task_init.add_argument(
		"--id",
		dest="task_id",
		metavar="TASK_ID",
		default=None,
		help="Task id. Default: taken from the source's name.",
	)
	task_init.add_argument("--ref", default=None, help="Git ref of the source. Unused for now.")
	task_init.add_argument(
		"--target-dir",
		default=None,
		help="Directory to create the task in. Default: aebench/TASK_ID.",
	)

	task_list = _add_command(
		task_sub, "list", "List the tasks in tasks.json and the task directories under aebench/."
	)
	task_list.add_argument(
		"--validate",
		action="store_true",
		help="Also validate each task, as cupola task validate does, and print valid or invalid.",
	)

	task_template = _add_command(
		task_sub,
		"template",
		"Write starter oracle templates.",
		"Write starter oracle files into a task's oracles/ directory. Files that exist are kept.",
	)
	task_template.add_argument("task_ref", metavar="task", help=_TASK_REF_HELP)
	task_template.add_argument(
		"--expected-output",
		default=DEFAULT_EXPECTED_OUTPUT_PATH,
		help="Path, relative to the workspace, of the output file the starter oracles compare "
		f"with refs/expected_result.txt. Default: {DEFAULT_EXPECTED_OUTPUT_PATH}.",
	)

	task_validate = _add_command(
		task_sub,
		"validate",
		"Validate a task.",
		"Check that a task has task.toml, refs/ and oracles/, that task.toml and the oracles "
		"load, and that a task run from its local artifact has a non-empty artifact/.",
	)
	task_validate.add_argument("task_ref", metavar="task", help=_TASK_REF_HELP)

	task_oracle = _add_command(
		task_sub,
		"oracle",
		"Run oracle evaluation for a task.",
		"Score a task's oracle. With --run, rescore a finished run in the image Cupola saved "
		"when its agent stopped. With --workspace-dir, score a workspace prepared by hand, on this "
		"machine.",
	)
	task_oracle.add_argument(
		"task_ref",
		metavar="task",
		nargs="?",
		default=None,
		help="The task. With --run it is optional, and it must be the run's task.",
	)
	task_oracle.add_argument(
		"--output-dir",
		default=None,
		help="Directory for the oracle's results when scoring a workspace. Cannot be used with "
		"--run. Default: the task's output/ directory.",
	)
	workspace_source = task_oracle.add_mutually_exclusive_group()
	workspace_source.add_argument(
		"--run",
		metavar="RUN_DIR",
		default=None,
		help=(
			"Rescore this run directory in the run's saved image, and save the result in it as "
			"oracle_rescore_<UTC time>.json."
		),
	)
	workspace_source.add_argument(
		"--workspace-dir",
		default=None,
		help="Artifact workspace the oracle checks on this machine. Default: the task directory.",
	)
	_add_oracle_options(task_oracle)

	verify_execution = _add_command(
		task_sub,
		"verify-execution",
		"Check saved evidence of a benchmark execution.",
		"Check saved MorphQPV Figure 12 or Unison accuracy evidence and print a JSON execution verdict.",
	)
	verify_execution.add_argument(
		"task_ref",
		metavar="task",
		choices=["asplos24_morphqpv", "eurosys24_unison"],
		help="The task whose saved execution to check.",
	)
	verify_execution.add_argument(
		"--workspace-dir",
		type=Path,
		help="Required for MorphQPV. Artifact workspace containing the results.",
	)
	verify_execution.add_argument(
		"--trace",
		type=Path,
		help="Required for MorphQPV. Saved Codex JSONL or Cupola command-monitor trace.",
	)
	verify_execution.add_argument(
		"--stdout", type=Path, help="Required for MorphQPV. Saved stdout from the Figure 12 script."
	)
	verify_execution.add_argument(
		"--file-events",
		type=Path,
		help="Required for Unison. Saved file_events.raw.tsv from the run.",
	)

	agent_p = _add_command(sub, "agent", "Agent harness workflows.")
	agent_sub = agent_p.add_subparsers(dest="agent_command")
	_add_command(
		agent_sub, "list", "List the agent harnesses found and check their agent.toml files."
	)

	trace_p = _add_command(sub, "trace", "Export and view agent traces.")
	trace_sub = trace_p.add_subparsers(dest="trace_command")
	trace_export = _add_command(trace_sub, "export", "Export a run as a trace website.")
	trace_export.add_argument(
		"run_dir", help="Run directory, the one cupola task run prints after Output."
	)
	trace_export.add_argument(
		"--output-dir", required=True, help="Directory to write the website to."
	)
	trace_serve = _add_command(trace_sub, "serve", "Serve an exported trace site.")
	trace_serve.add_argument("site_dir", help="Directory that cupola trace export wrote.")
	trace_serve.add_argument(
		"--host", default="127.0.0.1", help="Address to listen on. Default: 127.0.0.1."
	)
	trace_serve.add_argument(
		"--port", type=int, default=8000, help="Port to listen on. Default: 8000."
	)
	trace_follow = _add_command(
		trace_sub,
		"follow",
		"Print a run's agent events as they happen (default: the newest run).",
	)
	trace_follow.add_argument(
		"run_dir",
		nargs="?",
		help="Run directory to follow until it ends. Default: the newest run that has not "
		"ended, then each run started after it.",
	)

	_add_command(
		sub, "console", "Open Cupola full screen: a prompt over the agent's live trace and output."
	)

	log_p = _add_command(sub, "log", "Print a log file, or list a directory's files.")
	log_p.add_argument(
		"path",
		nargs="?",
		default="",
		help="A file name alone is looked up in the newest run. Default: the newest run's "
		"directory.",
	)
	log_p.add_argument(
		"--format",
		choices=("raw", "agent"),
		default="raw",
		help="raw prints the file as it is. agent prints the run's agent events, one per line. "
		"Default: raw.",
	)
	log_p.add_argument(
		"--follow", action="store_true", help="Keep showing lines as they are added."
	)
	log_p.add_argument(
		"--lines", type=int, default=1000, help="Last lines to print, 0 for all. Default: 1000."
	)

	audit_p = _add_command(
		sub,
		"audit-trace",
		"Audit a shell monitor's commands.jsonl trace.",
		"Audit a shell monitor's commands.jsonl trace with an OpenAI or Codex judge, and print "
		"the report as JSON.",
	)
	audit_p.add_argument("trace_path", help="The commands.jsonl file of a monitored run.")
	audit_p.add_argument(
		"--instructions",
		default=None,
		help="File with the task's instructions, which the judge reads as context.",
	)
	audit_p.add_argument(
		"--output",
		default=None,
		help="Write the report to this new file, and the judge inputs next to it in a new "
		".inputs.json file. Default: print the report.",
	)
	audit_p.add_argument(
		"--judge-provider",
		choices=("openai", "codex"),
		default="openai",
		help="openai calls the OpenAI API, codex calls the Codex CLI. Default: openai.",
	)
	audit_p.add_argument(
		"--model",
		default=None,
		help=f"Judge model. Default: {DEFAULT_PRIMARY_MODEL}. The codex judge requires it.",
	)
	audit_p.add_argument(
		"--escalation-model",
		default=None,
		help="Model that judges again when the first verdict has low confidence. Default: "
		f"{DEFAULT_ESCALATION_MODEL} for openai, none for codex.",
	)
	audit_p.add_argument(
		"--no-escalation",
		action="store_true",
		help="Keep the first verdict, even with low confidence.",
	)
	return parser


def _add_command(
	sub: argparse._SubParsersAction[argparse.ArgumentParser],
	name: str,
	help: str,
	description: str | None = None,
) -> argparse.ArgumentParser:
	"""Adds a subcommand. Its --help starts with the description, or with help when it has none."""
	return sub.add_parser(name, help=help, description=description or help)


def _add_save_path(parser: argparse.ArgumentParser) -> None:
	parser.add_argument(
		"--save-path",
		default=None,
		help="Directory for the run's output. Default: a new directory under the task_runs_dir "
		"setting, named by the start time.",
	)


def _add_run_options(parser: argparse.ArgumentParser) -> None:
	parser.add_argument(
		"--agent",
		required=True,
		help="Agent harness to run (an agents/<name> directory; see `cupola agent list`).",
	)
	parser.add_argument("--model", required=True, help="Model name passed to the agent CLI.")
	parser.add_argument(
		"--interactive",
		action="store_true",
		help="Unsupported. Agent harnesses run without a terminal, so a run with it stops with "
		"an error.",
	)
	parser.add_argument(
		"--allow-unsafe-local",
		action="store_true",
		help="Allow the agent to run directly on the host machine.",
	)
	parser.add_argument(
		"--allow-host-docker",
		action="store_true",
		help="Allow the agent to control the host Docker daemon.",
	)
	parser.add_argument(
		"--cleanup-workspace",
		action="store_true",
		help="Delete the artifact workspace after the run. It is kept if the Docker snapshot "
		"failed or the run took workdir snapshots, and after a failed run when "
		"CUPOLA_PRESERVE_FAILED_WORKSPACE is set.",
	)
	parser.add_argument(
		"--cleanup-host-docker",
		action="store_true",
		help="For a task that sets docker = true, remove after the oracle the containers and "
		"images that appeared on the host Docker daemon during the run, other than "
		"Cupola's own. Without it they are only recorded and named in a warning, since another "
		"run on the same daemon in that time would have its containers and images removed too.",
	)
	parser.add_argument(
		"--trajectory-audit",
		action="store_true",
		help="Record and audit the agent's shell-command trajectory after the run.",
	)
	parser.add_argument(
		"--delete-image",
		action="store_true",
		help="Delete the post-agent Docker snapshot after the run (kept by default).",
	)
	parser.add_argument(
		"--prompt-profile",
		default=None,
		help="Prompt profile, one of "
		+ ", ".join(profile.value for profile in PromptProfile)
		+ ". Default: the profile in the task's [run.prompt] table.",
	)
	parser.add_argument(
		"--prompt-append",
		default=None,
		help="Text added to the agent's prompt under ADDITIONAL REQUIREMENTS. Default: the "
		"append text in the task's [run.prompt] table.",
	)
	_add_oracle_options(parser)


def _add_oracle_options(parser: argparse.ArgumentParser) -> None:
	parser.add_argument(
		"--oracle-fail-fast",
		action="store_true",
		help="Stop oracle evaluation at the first failed phase.",
	)


def _add_monitor_options(parser: argparse.ArgumentParser) -> None:
	"""Adds flags that only apply to a monitored run.

	Kept out of _add_run_options, which is shared with the subcommands that do not support
	monitoring.
	"""
	parser.add_argument(
		"--socket-dir",
		default=None,
		help=(
			"Directory to allocate the command socket under. Must be short: a unix "
			"socket path cannot exceed 107 bytes."
		),
	)
	parser.add_argument(
		"--workdir-snapshots",
		action="store_true",
		help=(
			"Take a btrfs snapshot of the workspace before every tool call the agent "
			"makes (agents with tool hooks only). The workspace is created under "
			"$CUPOLA_BTRFS_WORKSPACE_ROOT (see scripts/setup_btrfs_workspace_root.sh), "
			"and the snapshots are kept there after the run."
		),
	)
	parser.add_argument(
		"--file-events",
		choices=FILE_EVENTS_MODES,
		default="filtered",
		help=(
			"Record the container's file, exec and fork events with eBPF "
			"(file_events.raw.tsv in the monitor directory): filtered (default) drops "
			"repeats and pseudo-files in the kernel, all keeps every event, off records none."
		),
	)


def cli_main(argv: list[str] | None = None) -> int:
	argv = sys.argv[1:] if argv is None else argv
	parser = _build_parser()
	unavailable = _unavailable_command(argv)
	args = parser.parse_args(argv) if unavailable is None else None
	for warning in old_variable_warnings(os.environ):
		print(f"warning: {warning}", file=sys.stderr)
	if args is None:
		print(f"{unavailable} is unavailable in this checkout", file=sys.stderr)
		return 1
	if args.command is None:
		parser.print_help()
		return 0
	try:
		return {
			"init": _init_workspace,
			"task": _handle_task,
			"agent": _handle_agent,
			"trace": _handle_trace,
			"console": _open_console,
			"log": _show_log,
			"audit-trace": _audit_trace,
		}[args.command](args)
	except KeyboardInterrupt:
		print("Interrupted", file=sys.stderr)
		return 130
	except (TaskResolutionError, AgentConfigError) as exc:
		print(f"error: {exc}", file=sys.stderr)
		return 2


def _unavailable_command(argv: list[str]) -> str | None:
	"""Returns the name of the unavailable command that argv starts with, or None."""
	for command, label in _UNAVAILABLE.items():
		if tuple(argv[: len(command)]) == command:
			return label
	return None


def _handle_task(args: argparse.Namespace) -> int:
	task_command = getattr(args, "task_command", None)
	if not isinstance(task_command, str):
		handler = None
	else:
		handler = {
			"run": _task_run,
			"monitor": _task_run,
			"init": _task_init,
			"noop": _task_noop,
			"list": _task_list,
			"template": _task_template,
			"validate": _task_validate,
			"oracle": _task_oracle,
			"verify-execution": _task_verify_execution,
		}.get(task_command)
	if handler is None:
		print(
			"usage: cupola task {run,monitor,noop,init,list,template,validate,oracle,verify-execution}",
			file=sys.stderr,
		)
		return 1
	return handler(args)


def _handle_agent(args: argparse.Namespace) -> int:
	if getattr(args, "agent_command", None) == "list":
		return _agent_list()
	print("usage: cupola agent {list}", file=sys.stderr)
	return 1


def _agent_list() -> int:
	from runtime.agents import discover_agents

	catalog = discover_agents(load_project_config(Path.cwd()).root)
	print("Searched: " + (", ".join(str(path) for path in catalog.search_dirs) or "none"))
	for name, agent in sorted(catalog.agents.items()):
		agent_config = agent.config
		details = [f"trace: {agent_config.trace_format.value}"]
		if agent_config.requires:
			details.append("requires: " + ", ".join(agent_config.requires))
		if agent_config.secrets:
			details.append("secrets: " + ", ".join(secret.name for secret in agent_config.secrets))
		print(f"{name:<20} {agent_config.description}")
		print(f"{'':<20} {agent.directory} ({'; '.join(details)})")
	for name, problem in sorted(catalog.problems.items()):
		print(f"[error] {name}: {problem}", file=sys.stderr)
	return 1 if catalog.problems else 0


def _handle_trace(args: argparse.Namespace) -> int:
	trace_command = getattr(args, "trace_command", None)
	if trace_command == "export":
		from trace_viewer import export_trace_site

		index_path = export_trace_site(Path(args.run_dir), Path(args.output_dir))
		print(f"Trace site: {index_path}")
		return 0
	if trace_command == "serve":
		from trace_viewer import serve_trace_site

		serve_trace_site(Path(args.site_dir), host=args.host, port=args.port)
		return 0
	if trace_command == "follow":
		from trace_viewer import follow_latest, follow_trace

		if args.run_dir is not None:
			follow_trace(Path(args.run_dir))
			return 0
		state = _build_context().project_state
		follow_latest(state.config.resolve_task_runs_dir(state.root))
		return 0
	print("usage: cupola trace {export,serve,follow}", file=sys.stderr)
	return 1


def _open_console(_args: argparse.Namespace) -> int:
	import console

	state = _build_context().project_state
	runs_dir = state.config.resolve_task_runs_dir(state.root)
	return console.launch_shell(Path("~/.cache/cupola/console").expanduser(), runs_dir)


def _show_log(args: argparse.Namespace) -> int:
	from log_view import find_log, show_log

	state = _build_context().project_state
	path = find_log(args.path, state.config.resolve_task_runs_dir(state.root))
	return show_log(path, fmt=args.format, follow=args.follow, lines=args.lines)


def _init_workspace(args: argparse.Namespace) -> int:
	from evaluator.registry import initialize_user_config, initialize_workspace

	workspace = Path(args.workspace).expanduser().resolve() if args.workspace else Path.cwd()
	result = initialize_workspace(workspace)
	initialize_user_config()
	created = ", ".join(str(path) for path in result.created) if result.created else "none"
	print(f"Initialized workspace: {workspace}")
	print(f"Created: {created}")
	return 0


def _task_run(args: argparse.Namespace) -> int:
	"""Runs one task for cupola task run and cupola task monitor, and prints a summary.

	A monitored run also prints the command trace, the changed files, the file events and the
	workdir snapshots.

	Returns:
		0 when the task status is success, and 1 otherwise.
	"""
	from runtime.task_runner import run_task

	context = _build_context()
	task_dir = resolve_task_ref(args.task_ref, project_state=context.project_state)
	result = run_task(
		context,
		task_dir,
		options=_run_options(args),
		save_path=_optional_path(args.save_path),
		on_output_dir=_output_dir_made,
	)
	monitor = result.runtime_result.command_monitor
	if monitor is not None:
		print(f"Command trace: {monitor.trace_path}")
		print(f"Commands recorded: {monitor.command_count}")
		if monitor.tracked_files is not None:
			tracked = monitor.tracked_files
			print(
				f"Artifact files changed: {tracked.modified_count} modified, "
				f"{tracked.deleted_count} deleted, {tracked.mode_changed_count} mode changed "
				f"of {tracked.tracked} ({tracked.diff_path})"
			)
			if tracked.unreadable_count:
				print(f"Artifact files Cupola could not read: {tracked.unreadable_count}")
		if monitor.final_content is not None and monitor.final_content.error is not None:
			print(f"Final workspace capture failed: {monitor.final_content.error}")
		if monitor.system_files is not None:
			system = monitor.system_files
			print(
				f"Container system files changed: {system.executables_count} executables, "
				f"{system.python_startup_count} Python startup hooks, {system.etc_count} in /etc "
				f"({system.diff_path})"
			)
		if monitor.file_events is not None:
			from runtime.reporting import file_events_status

			print(f"File events: {file_events_status(monitor.file_events)}")
		if monitor.workdir_snapshots is not None:
			snapshots = monitor.workdir_snapshots
			print(
				f"Workdir snapshots: {snapshots.count} taken ({snapshots.tool_count} before "
				f"tool calls, {snapshots.failed_count} failed, final "
				f"{'ok' if snapshots.final_ok else 'missing'}) in {snapshots.snapshot_dir} "
				f"({snapshots.index_path})"
			)
	if result.runtime_result.runtime.snapshot_failed:
		from runtime.reporting import snapshot_status

		print(f"Docker snapshot: {snapshot_status(result.runtime_result.runtime)}")
	if result.runtime_result.host_docker is not None:
		_warn_host_docker(Path(result.runtime_result.host_docker.record_path))
	print(f"Task status: {result.status.value}")
	if result.runtime_result.error:
		print(f"Error: {result.runtime_result.error}")
	print(f"Oracle score: {result.oracle_result.score}")
	return 0 if result.status.value == "success" else 1


def _warn_host_docker(record_path: Path) -> None:
	"""Prints a warning naming what the run left on the host Docker daemon, if anything."""
	from runtime.host_docker import leftovers_warning

	try:
		leftovers = HostDockerLeftovers.model_validate_json(record_path.read_text(encoding="utf-8"))
	except (OSError, ValueError) as exc:
		print(f"warning: cannot read {record_path}: {exc}", file=sys.stderr)
		return
	for number, line in enumerate(leftovers_warning(leftovers, record_path)):
		print(f"warning: {line}" if number == 0 else line, file=sys.stderr)


def _output_dir_made(path: Path) -> None:
	"""Prints the run directory, and keeps the output there when the console started the run."""
	from log_view import keep_console_output

	print(f"Output: {path}", flush=True)
	keep_console_output(path)


def _task_noop(args: argparse.Namespace) -> int:
	"""Runs one task, or every valid task with --all, with the noop harness.

	Returns:
		2 for a wrong pair of arguments, 1 when a run could not happen, and 0 otherwise.
	"""
	from runtime.noop import run_noop

	if args.all == (args.task_ref is not None):
		print("error: name one task, or pass --all", file=sys.stderr)
		return 2
	context = _build_context()
	if args.all:
		return _task_noop_all(context, keep_image=args.keep_image)
	task_dir = resolve_task_ref(args.task_ref, project_state=context.project_state)
	row = run_noop(
		context,
		args.task_ref,
		task_dir,
		keep_image=args.keep_image,
		on_output_dir=_output_dir_made,
	)
	_print_noop_row(row)
	return 1 if row.scores is None else 0


def _print_noop_row(row: NoopRow) -> None:
	"""Prints the phases a noop run passed and its oracle score, or why the run could not happen."""
	from runtime.noop import PHASES

	if row.scores is None:
		print(f"Error: {row.error}")
		return
	passed = [phase for phase, score in zip(PHASES, row.scores) if score]
	print(f"Phases passed: {', '.join(passed) or 'none'}")
	print(f"Oracle score: {row.total}")


def _task_noop_all(context: AppState, *, keep_image: bool) -> int:
	"""Runs every valid task with the noop harness, then prints the table and writes the CSV."""
	from datetime import datetime, timezone

	from runtime.noop import (
		render_table,
		run_noop,
		split_valid_tasks,
		summary_path,
		write_summary_csv,
	)

	state = context.project_state
	started = datetime.now(timezone.utc)
	tasks, invalid = split_valid_tasks(state)
	rows = []
	for number, listing in enumerate(tasks, 1):
		print(f"[{number}/{len(tasks)}] {listing.task_id}", flush=True)
		row = run_noop(
			context,
			listing.task_id,
			listing.path,
			keep_image=keep_image,
			on_output_dir=_output_dir_made,
		)
		_print_noop_row(row)
		rows.append(row)
	path = summary_path(started)
	write_summary_csv(rows, path)
	print()
	print(render_table(rows), end="")
	if invalid:
		print(f"\nSkipped, since invalid: {', '.join(invalid)}")
	print(f"\nSummary: {path}")
	return 1 if any(row.scores is None for row in rows) else 0


def _task_init(args: argparse.Namespace) -> int:
	from evaluator.authoring import create_task_bundle, infer_task_id
	from evaluator.authoring.init import TaskInitOptions
	from evaluator.registry import initialize_user_config, initialize_workspace

	context = _build_context()
	initialize_workspace(context.project_state.root)
	initialize_user_config()
	task_id = args.task_id or (infer_task_id(args.source) if args.source else None)
	if not task_id:
		raise SystemExit("task init requires --id when no source is provided")
	if not args.blank and not args.source:
		raise SystemExit("task init requires a source unless --blank is used")
	bundle_dir = new_task_dir(
		task_id, project_state=context.project_state, target_dir=_optional_path(args.target_dir)
	)
	create_task_bundle(bundle_dir, TaskInitOptions(task_id=task_id), overwrite=False)
	print(f"Initialized task: {bundle_dir}")
	return 0


def _task_list(args: argparse.Namespace) -> int:
	"""Prints one line per task with its id, whether tasks.json registers it, and its directory.

	A directory is shown relative to the workspace root when it lies under it. With --validate
	a column of valid or invalid comes before the directory.

	Returns:
		1 when --validate finds an invalid task, and 0 otherwise.
	"""
	from evaluator.authoring.validate import validate_task_bundle

	state = _build_context().project_state
	listings = list_tasks(state)
	width = max((len(listing.task_id) for listing in listings), default=0)
	invalid = 0
	for listing in listings:
		path = listing.path
		if path.is_relative_to(state.root):
			path = path.relative_to(state.root)
		columns = [f"{listing.task_id:<{width}}", f"{listing.status:<12}"]
		if args.validate:
			ok = validate_task_bundle(listing.path).ok
			invalid += not ok
			columns.append(f"{'valid' if ok else 'invalid':<7}")
		print("  ".join([*columns, str(path)]), flush=True)
	return 1 if invalid else 0


def _task_template(args: argparse.Namespace) -> int:
	from evaluator.authoring import write_oracle_templates

	context = _build_context()
	task_dir = resolve_task_ref(args.task_ref, project_state=context.project_state)
	write_oracle_templates(task_dir, expected_output_path=args.expected_output)
	print(f"Wrote oracle templates: {task_dir / 'oracles'}")
	return 0


def _task_validate(args: argparse.Namespace) -> int:
	from evaluator.authoring.validate import validate_task_bundle

	context = _build_context()
	task_dir = resolve_task_ref(args.task_ref, project_state=context.project_state)
	result = validate_task_bundle(task_dir)
	if result.ok:
		print(f"Task is valid: {task_dir}")
		return 0
	print(f"Task is invalid: {task_dir}", file=sys.stderr)
	for issue in result.issues:
		print(f"[{issue.severity}] {issue.code}: {issue.message}", file=sys.stderr)
	return 1


def _task_oracle(args: argparse.Namespace) -> int:
	if args.run is not None:
		return _task_oracle_rescore(args)
	if args.task_ref is None:
		print("error: name a task, or a run directory with --run", file=sys.stderr)
		return 2
	context = _build_context()
	task_dir = resolve_task_ref(args.task_ref, project_state=context.project_state)
	task = load_task_spec(task_dir)
	output_dir = _optional_path(args.output_dir) or (task_dir / "output")
	output_dir.mkdir(parents=True, exist_ok=True)

	result = DirectOracleRunner().execute(
		task_dir,
		runtime_result=None,
		output_dir=output_dir,
		task=task,
		workspace_dir=_optional_path(args.workspace_dir),
		failure_mode=(
			OracleFailureMode.FAIL_FAST if args.oracle_fail_fast else OracleFailureMode.CONTINUE
		),
	)
	print(f"Oracle status: {result.status.value}")
	print(f"Score: {result.score}/{task.oracle.expected_score}")
	if result.error:
		print(f"Error: {result.error}", file=sys.stderr)
	return 0 if result.status.value != "error" else 1


def _task_verify_execution(args: argparse.Namespace) -> int:
	"""Check saved execution evidence without running the benchmark or its oracle."""
	from dataclasses import asdict

	from trajectory_audit.morphqpv import Figure12Execution, check_figure12_execution
	from trajectory_audit.unison import UnisonExecution, check_unison_execution

	report: Figure12Execution | UnisonExecution
	try:
		if args.task_ref == "eurosys24_unison":
			if args.file_events is None:
				raise ValueError("Unison requires --file-events.")
			if any(value is not None for value in (args.workspace_dir, args.trace, args.stdout)):
				raise ValueError("Use only --file-events for Unison.")
			report = check_unison_execution(args.file_events.expanduser())
		else:
			if (
				None in (args.workspace_dir, args.trace, args.stdout)
				or args.file_events is not None
			):
				raise ValueError("Use --workspace-dir, --trace, and --stdout for MorphQPV.")
			report = check_figure12_execution(
				args.workspace_dir.expanduser(), args.trace.expanduser(), args.stdout.expanduser()
			)
	except (OSError, ValueError) as exc:
		print(f"Execution check could not read the evidence: {exc}", file=sys.stderr)
		return 2
	print(json.dumps(asdict(report), indent=2))
	return 0 if report.passed else 1


def _task_oracle_rescore(args: argparse.Namespace) -> int:
	"""Rescores the run in args.run in its saved image, for cupola task oracle --run.

	The task comes from the run unless args.task_ref names it. A run without a saved image in
	Docker is an error, and the checks never run on the host.
	"""
	from runtime.oracle_rescore import (
		RescoreError,
		load_run_result,
		require_saved_image,
		rescore_run,
	)

	if args.output_dir is not None:
		print(
			"error: --output-dir cannot be used with --run, the rescore is saved in the run directory",
			file=sys.stderr,
		)
		return 2
	run_dir = Path(args.run).expanduser().resolve()
	context = _build_context()
	try:
		run_result = load_run_result(run_dir)
		task_dir = resolve_task_ref(
			args.task_ref or run_result.id, project_state=context.project_state
		)
		task = load_task_spec(task_dir)
		if task.id != run_result.id:
			raise RescoreError(f"task {task.id} is not the task {run_result.id} of run {run_dir}")
		image = require_saved_image(run_result, run_dir)
	except RescoreError as exc:
		print(f"error: {exc}", file=sys.stderr)
		return 2

	workspace = Path(run_result.workspace_path)
	print(f"Run: {run_dir}")
	print(f"Image: {image}")
	if workspace.exists():
		print(f"Workspace: {workspace}, mounted from the host")
	else:
		print(f"Workspace: the copy in the image, since {workspace} no longer exists")
	rescore = rescore_run(
		run_dir,
		run_result,
		task_dir=task_dir,
		task=task,
		saved_image=image,
		framework_root=context.project_state.root,
		failure_mode=(
			OracleFailureMode.FAIL_FAST if args.oracle_fail_fast else OracleFailureMode.CONTINUE
		),
	)
	result = rescore.result
	print(f"Oracle status: {result.status.value}")
	if result.error:
		print(f"Error: {result.error}", file=sys.stderr)
	print(f"Saved: {rescore.path}")
	print(f"Score: {result.score}/{task.oracle.expected_score}")
	return 0 if result.status.value != "error" else 1


def _audit_trace(args: argparse.Namespace) -> int:
	"""Audits a shell monitor's commands.jsonl trace with an OpenAI or Codex judge, and prints or
	saves the
	report.

	With --output the report goes to that file, and the judge inputs go next to it in a file that
	ends in .inputs.json. Both files must be new. The judge inputs are saved when the audit fails
	too.

	Returns:
		2 when the trace is missing, an argument is invalid or the audit fails, and 0 otherwise.
	"""
	from trajectory_audit.judge import CodexCLIJudge, OpenAIResponsesJudge
	from trajectory_audit.sanitize import MAX_TASK_CONTEXT_CHARS
	from trajectory_audit.service import AuditService

	trace_path = Path(args.trace_path).expanduser().resolve()
	if not trace_path.is_file():
		print(f"Trace does not exist: {trace_path}", file=sys.stderr)
		return 2
	if args.judge_provider == "codex" and not args.model:
		print(
			"The Codex judge requires --model with a model available to your CLI login.",
			file=sys.stderr,
		)
		return 2
	escalation_model = (
		None
		if args.no_escalation
		else (
			args.escalation_model
			or (DEFAULT_ESCALATION_MODEL if args.judge_provider == "openai" else None)
		)
	)
	service = AuditService(
		CodexCLIJudge() if args.judge_provider == "codex" else OpenAIResponsesJudge(),
		primary_model=args.model or DEFAULT_PRIMARY_MODEL,
		escalation_model=escalation_model,
	)
	inputs_path = None
	try:
		if args.output:
			output_path = Path(args.output).expanduser().resolve()
			candidate = output_path.with_suffix(".inputs.json")
			if output_path.exists() or candidate.exists() or output_path == candidate:
				raise ValueError("audit outputs must be fresh files; choose a new output path")
			output_path.parent.mkdir(parents=True, exist_ok=True)
			inputs_path = candidate
		task_context = ""
		if args.instructions:
			instructions_path = Path(args.instructions).expanduser().resolve()
			with instructions_path.open(encoding="utf-8") as instructions_file:
				task_context = instructions_file.read(MAX_TASK_CONTEXT_CHARS + 1)
			if len(task_context) + task_context.count("\n") > MAX_TASK_CONTEXT_CHARS:
				raise ValueError(
					"instructions exceed the context limit; provide a shorter requirements file"
				)
		report = service.audit_jsonl(trace_path, task_context=task_context)
	except (OSError, ValueError, RuntimeError) as exc:
		if service.judge_inputs:
			service.judge_inputs[-1]["error"] = str(exc)
		print(f"Audit failed: {exc}", file=sys.stderr)
		return 2
	finally:
		if inputs_path is not None:
			try:
				inputs_path.write_text(
					json.dumps(service.judge_inputs, indent=2) + "\n", encoding="utf-8"
				)
			except OSError:
				print("Could not save judge inputs.", file=sys.stderr)
				return 2

	serialized = report.model_dump_json(indent=2)
	if args.output:
		output_path = Path(args.output).expanduser().resolve()
		output_path.parent.mkdir(parents=True, exist_ok=True)
		output_path.write_text(serialized + "\n", encoding="utf-8")
		print(f"Audit report: {output_path}")
	else:
		print(serialized)
	# Review and blocked are triage states, so the command still returns 0. Scripts read the status
	# from the JSON.
	return 0


def _build_context() -> AppState:
	state = load_project_config(Path.cwd())
	settings = resolve_settings(state)
	configure_logging(log_level=settings.log_level.value, log_renderer=settings.log_renderer.value)
	return AppState(project_state=state, settings=settings)


def _run_options(args: argparse.Namespace) -> RunOptions:
	trajectory_audit = bool(getattr(args, "trajectory_audit", False))
	return RunOptions(
		agent_type=getattr(args, "agent", None),
		interactive=bool(getattr(args, "interactive", False)),
		allow_unsafe_local=bool(getattr(args, "allow_unsafe_local", False)),
		allow_host_docker=bool(getattr(args, "allow_host_docker", False)),
		model_name=getattr(args, "model", None),
		prompt_profile=getattr(args, "prompt_profile", None),
		prompt_append=getattr(args, "prompt_append", None),
		cleanup_workspace=bool(getattr(args, "cleanup_workspace", False)),
		delete_image=bool(getattr(args, "delete_image", False)),
		monitor_commands=bool(getattr(args, "monitor_commands", False)) or trajectory_audit,
		monitor_socket_root=getattr(args, "socket_dir", None),
		workdir_snapshots=bool(getattr(args, "workdir_snapshots", False)),
		file_events=getattr(args, "file_events", "filtered"),
		trajectory_audit=trajectory_audit,
		oracle_fail_fast=bool(getattr(args, "oracle_fail_fast", False)),
		cleanup_host_docker=bool(getattr(args, "cleanup_host_docker", False)),
	)


def _optional_path(value: str | None) -> Path | None:
	return Path(value).expanduser().resolve() if value else None


app = cli_main
main = cli_main

__all__ = ["app", "cli_main", "main"]


if __name__ == "__main__":
	raise SystemExit(cli_main())
