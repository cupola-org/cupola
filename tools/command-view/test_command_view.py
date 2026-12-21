"""Tests that command_view prints the monitor's recorded commands in each view, for both record formats."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import command_view  # noqa: E402

HEADER = "   #  START     STATUS  EXIT   TIME     FILES  NESTED  COMMAND"
SNAPSHOT = "/run/aebench-agent/state/.claude/shell-snapshots/snapshot-bash-1-abc.sh"
OUT = {}


def claude(command):
	quoted = "'" + command.replace("'", "'\\''") + "'"
	return ["/bin/bash", "-c", f"source {SNAPSHOT} 2>/dev/null || true && shopt -u extglob 2>/dev/null || true && eval {quoted} < /dev/null && pwd -P >| /tmp/claude-8a99-cwd"]


def record(cid, start, argv, ms, exit_code=0, out=None, err=None, modified=(), created=(), **extra):
	"""An end record in the format that writes one line per command."""
	OUT[cid] = (out, err)
	return {
		"command_id": cid, "argv": argv, "cwd": "/repo", "pid": 100, "exit_code": exit_code, "signal": None, "complete": True,
		"stdout": {"capture": "captured" if out else "none", "path": f"stream/{cid}/stdout.log" if out else None, "bytes_received": len(out or "")},
		"stderr": {"capture": "captured" if err else "none", "path": f"stream/{cid}/stderr.log" if err else None, "bytes_received": len(err or "")},
		"monitors": {
			"timing": {"started_at": f"2026-11-25T{start}.000000+00:00", "duration_ms": ms},
			"file_snapshot": {"created": list(created), "modified": list(modified), "deleted": [],
				"total_created": len(created), "total_modified": len(modified), "total_deleted": 0},
		},
		**extra,
	}


LONG = "cd /repo/kondoPrototypes && ./verify-all > /tmp/verify-all.log 2>&1; echo rc=$?; cp /tmp/verify-all.log verify-all.log"

# Written as each command finishes, in the format without start records or parent links.
OLD = [
	record("p", "03:18:40", ["/bin/bash", "-c", "echo SHELL_CHECK_OK"], 3, out="SHELL_CHECK_OK\n"),
	record("e", "03:18:44", ["/bin/bash", "-c", "env"], 46, out="PATH=/usr/bin\n"),
	record("m", "03:19:05", claude("make\n&& echo done"), 400, exit_code=2, err="\n".join(f"error {i}" for i in range(8)), modified=["build/a.o"]),
	record("v", "03:19:10", claude(LONG), 441000, out="rc=0\nVerifying A\nok A\nVerifying B\nok B\nVerifying C\nok C", created=["verify-all.log"]),
	# Codex runs its command through a wrapper that execs the same command.
	record("w", "03:27:00", ["/bin/bash", "-c", "__CODEX_SNAPSHOT_OVERRIDE_0=x\nexec '/bin/bash' -c 'ls /repo'"], 109),
	record("x", "03:27:00", ["/bin/bash", "-c", "ls /repo"], 97),
	record("z", "03:28:00", ["/usr/bin/bash", "-c", ". '/run/s/shell-snapshots/snapshot-bash-1.sh' 2>/dev/null || true\n. '/run/s/startup.sh'\npython3 train.py\n__zcode_status=$?\nexit \"$__zcode_status\""], 2000, exit_code=None, signal=9),
]


def new(cid, event, start, argv, parent=None, depth=0, link="none", **end):
	"""A start or end record in the format with process context and parent links."""
	base = {"run_id": "r1", "command_id": cid, "argv": argv, "cwd": "/ws", "pid": 101 + depth, "ppid": 90, "pgid": 101, "sid": 90,
		"start_ticks": 5101, "stdio": ["/dev/null", "pipe:[300]", "pipe:[301]"], "ancestry": [{"pid": 90, "start_ticks": 4000, "pname": "node"}],
		"parent_command_id": parent, "root_command_id": "a", "depth": depth, "parent_link": link, "event": event,
		"monitors": {"timing": {"started_at": f"2026-11-20T{start}.000000+00:00"}}}
	if event == "end":
		base.update({"end_reason": "end_frame", "complete": True, "exit_code": 0, "signal": None, "orphans": [],
			"stdout": {"capture": "none", "path": None, "bytes_received": 0}, "stderr": {"capture": "none", "path": None, "bytes_received": 0}})
		base.update(end)
	return base


NEW = [
	new("b", "end", "10:00:01", ["bash", "-c", "cc -c src/a.c"], parent="a", depth=1, link="live",
		monitors={"timing": {"started_at": "2026-11-20T10:00:01.000000+00:00", "duration_ms": 2000}}),
	new("a", "start", "10:00:00", claude("make test")),
	new("b", "start", "10:00:01", ["bash", "-c", "cc -c src/a.c"], parent="a", depth=1, link="live"),
	new("c", "end", "10:01:00", ["bash", "-c", "python3 train.py"], parent="a", depth=1, link="adopted", end_reason="broker_shutdown", complete=False, exit_code=None,
		monitors={"timing": {"started_at": "2026-11-20T10:01:00.000000+00:00", "duration_ms": 60000}}),
	new("d", "start", "10:02:00", ["bash", "-c", "sleep 600"], parent="c", depth=2, link="live"),
	new("a", "end", "10:00:00", claude("make test"), orphans=[{"pid": 140, "pname": "python3"}],
		monitors={"timing": {"started_at": "2026-11-20T10:00:00.000000+00:00", "ended_at": "2026-11-20T10:00:05.000000+00:00", "duration_ms": 5000}}),
]


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
	monkeypatch.setenv("COLUMNS", "200")

	def run(records, *args, target=None):
		log = tmp_path / "commands.jsonl"
		log.write_text("".join(json.dumps(r) + "\n" for r in records))
		for cid, (out, err) in OUT.items():
			for name, text in (("stdout", out), ("stderr", err)):
				if text:
					(tmp_path / "stream" / cid).mkdir(parents=True, exist_ok=True)
					(tmp_path / "stream" / cid / f"{name}.log").write_text(text)
		command_view.main([str(target or log), *args])
		return capsys.readouterr().out.splitlines()

	return run


def test_compact_is_the_default_and_hides_setup_commands(run):
	assert run(OLD) == run(OLD, "--compact") == [
		HEADER,
		"   1  03:19:05  fail    2      0.4s     1      -       make && echo done",
		"   2  03:19:10  ok      0      7m21s    1      -       " + LONG[:77] + "...",
		"   3  03:27:00  ok      0      0.1s     0      -       ls /repo",
		"   4  03:28:00  signal  sig9   2.0s     0      -       python3 train.py",
	]


def test_compact_command_width_is_configurable(run):
	assert run(OLD, "--width", "20")[2].endswith("  cd /repo/kondoPro...")


def test_new_format_joins_start_and_end_records_and_nests_by_parent(run):
	assert run(NEW) == [HEADER, "   1  10:00:00  ok      0      5.0s     -      +3      make test"]
	out = run(NEW, "--expanded")
	assert out == [
		"#1  10:00:00  ok  exit 0  5.0s  cwd /ws",
		"\tmake test",
		"\tnested (3)",
		"\t\t#1.1  ok  2.0s  cc -c src/a.c",
		"\t\t#1.2  cut  1m00s  python3 train.py  (adopted)",
		"\t\t\t#1.2.1  open  -  sleep 600",
	]


def test_expanded_splits_the_command_and_shows_files_and_the_ends_of_each_stream(run):
	out = run(OLD, "--expanded")
	make = out.index("#1  03:19:05  fail  exit 2  0.4s  cwd /repo")
	assert out[make + 1 : make + 11] == [
		"\tmake", "\t&& echo done",
		"\tfiles: 0 created, 1 modified, 0 deleted", "\t\tmodified  build/a.o",
		"\t!> error 0", "\t   error 1", "\t   ... 4 more lines ...", "\t   error 6", "\t   error 7", "",
	]
	verify = out.index("#2  03:19:10  ok  exit 0  7m21s  cwd /repo")
	assert "\t-> rc=0" in out[verify:] and "\t   ... 3 more lines ..." in out[verify:]
	# The Codex wrapper and the shell it execs are one command.
	assert sum(row.endswith("ls /repo") for row in out) == 1 and "\tls /repo" in out and "\tnested" not in "\n".join(out)
	assert "SHELL_CHECK_OK" not in "\n".join(out)


def test_verbose_prints_setup_commands_process_context_and_every_field(run):
	out = run(OLD, "--verbose")
	assert out[0] == "=" * 79
	assert out[1].startswith("setup  03:18:40  ok  exit 0") and out[1].endswith("echo SHELL_CHECK_OK")
	assert "\t\tSHELL_CHECK_OK" in out
	assert all(f"\t\terror {i}" in out for i in range(8))
	assert "\t\tmonitors.file_snapshot.modified: [\"build/a.o\"]" in out
	new_out = run(NEW, "--verbose")
	head = new_out.index("#1  10:00:00 -> 10:00:05  ok  exit 0  5.0s")
	assert new_out[head + 1 : head + 3] == ["\tcwd: /ws", "\tcommand"]
	for row in ("\tprocess: pid 101  ppid 90  pgid 101  sid 90  start_ticks 5101", "\tparent: - (none), root a, depth 0",
			"\tancestry: node[90]", "\tstdio: 0=/dev/null  1=pipe:[300]  2=pipe:[301]", "\torphans: 1", "\t\tpid 140  python3", "\tend_reason: end_frame"):
		assert row in new_out[head:]
	# The end line lists only what the start line did not already say.
	end = new_out.index("\tline 6 (end)", head)
	assert new_out[end + 1] == "\t\tevent: end"
	assert any(row.startswith("\t\t... ") and row.endswith(" fields as in the line above") for row in new_out[end:])
	assert "#1.2.1  10:02:00  open  exit -  -" in new_out
	assert new_out[-1] == "=" * 79


def test_a_monitor_folder_or_the_run_folder_next_to_it_finds_the_log(run, tmp_path):
	direct = run(OLD)
	assert run(OLD, target=tmp_path) == direct
	monitor = tmp_path / "case" / "monitor"
	monitor.mkdir(parents=True)
	(monitor / "commands.jsonl").write_text("".join(json.dumps(r) + "\n" for r in NEW))
	(tmp_path / "case" / "run").mkdir()
	command_view.main([str(tmp_path / "case" / "run")])


def test_a_run_folder_finds_the_log_its_result_names_under_the_case_monitor_folder(run, tmp_path, capsys):
	"""aebench writes <case>/<stamp>/result.jsonl and the log to <case>/monitor/<run_token>/commands.jsonl."""
	direct = run(OLD)
	trace = tmp_path / "case" / "monitor" / "9f2c1ab4"
	trace.mkdir(parents=True)
	(tmp_path / "commands.jsonl").rename(trace / "commands.jsonl")
	(tmp_path / "stream").rename(trace / "stream")
	stamp = tmp_path / "case" / "2026-11-25_03-18-00_000000"
	stamp.mkdir()
	# The trace_path the run recorded is gone once the runs are copied elsewhere; the token still finds the log.
	result = {"id": "case", "command_monitor": {"run_token": "9f2c1ab4", "trace_path": "/moved/commands.jsonl"}}
	(stamp / "result.jsonl").write_text(json.dumps(result) + "\n")
	command_view.main([str(stamp)])
	assert capsys.readouterr().out.splitlines() == direct


def test_a_missing_log_is_a_one_line_error(tmp_path):
	with pytest.raises(SystemExit) as exit:
		command_view.main([str(tmp_path / "nowhere")])
	assert exit.value.code == f"command_view: no commands.jsonl at {tmp_path / 'nowhere'}"


def test_secrets_in_the_environment_are_redacted_from_streams(run, monkeypatch):
	monkeypatch.setenv("MY_API_KEY", "sk-supersecret123")
	out = run([record("s", "03:00:00", ["bash", "-c", "cat key"], 5, out="key sk-supersecret123")], "--expanded")
	assert "\t-> key [REDACTED]" in out


def rows_of(out):
	return [row.split(None, 7)[-1] for row in out[1:]]


def test_every_agent_wrapper_is_unwrapped(run):
	no_source = ["/bin/bash", "-c", "-l", "shopt -u extglob 2>/dev/null || true && { \\builtin unalias -- 'unsetenv'; } >/dev/null 2>&1 || true && eval 'ls -la' < /dev/null && pwd -P >| /tmp/claude-6559-cwd"]
	requoted = ["/bin/bash", "-c", "-l", "shopt -u extglob 2>/dev/null || true && eval 'echo '\"'\"'hi there'\"'\"'' < /dev/null && pwd -P >| /tmp/claude-6559-cwd"]
	zcode_background = ["/usr/bin/bash", "-c", ". '/run/s/shell-snapshots/snapshot-bash-1.sh' 2>/dev/null || true\n. '/run/s/startup.sh'\nnohup ./run.sh > log 2>&1 &"]
	codex_inner_exec = ["/bin/bash", "-c", "__CODEX_SNAPSHOT_OVERRIDE_0=x\nexec '/bin/bash' -c 'cd /repo\nexec python run.py'"]
	records = [record(str(i), f"03:0{i}:00", argv, 5) for i, argv in enumerate((no_source, requoted, zcode_background, codex_inner_exec))]
	assert rows_of(run(records)) == ["ls -la", "echo 'hi there'", "nohup ./run.sh > log 2>&1 &", "cd /repo exec python run.py"]


def test_codex_wrappers_pair_with_their_exec_even_when_other_commands_run_between(run):
	wrap = ["/bin/bash", "-c", "__CODEX_SNAPSHOT_OVERRIDE_0=x\nexec '/bin/bash' -c 'make'"]
	records = [
		record("w", "03:00:00", wrap, 100),
		record("o", "03:00:00", ["/bin/bash", "-c", "ls"], 10),  # a parallel command in between
		# The exec ends a fraction of a millisecond after the wrapper's rounded end.
		{**record("x", "03:00:00", ["/bin/bash", "-c", "make"], 100), "monitors": {"timing": {"started_at": "2026-11-25T03:00:00.000400+00:00", "duration_ms": 100}}},
	]
	assert rows_of(run(records)) == ["make", "ls"]
	verbose = run(records, "--verbose")
	assert "\texec'd as x (Codex runs the command again in the shell it execs)" in verbose


def test_identical_commands_that_are_not_codex_wrappers_stay_apart(run):
	again = [record("a", "03:00:00", ["/bin/bash", "-c", "./configure"], 100), record("b", "03:00:00", ["/bin/bash", "-c", "./configure"], 50)]
	assert rows_of(run(again)) == ["./configure", "./configure"]


def test_a_skipped_file_snapshot_is_not_zero_files(run):
	skipped = record("s", "03:00:00", ["bash", "-c", "make"], 5)
	skipped["monitors"]["file_snapshot"] = {"skipped": "workspace exceeds 20000 files"}
	assert run([skipped])[1].split()[5] == "skip"
	assert "\tfiles: skipped (workspace exceeds 20000 files)" in run([skipped], "--expanded")


def test_files_outside_tracked_files_count_and_are_listed(run):
	"""With tracked_files.json the snapshot keeps the other files in the _untracked lists, where most outputs land."""
	build = record("u", "03:00:00", ["bash", "-c", "make"], 5, modified=["Makefile"])
	build["monitors"]["file_snapshot"].update({"scope": "tracked+untracked", "created_untracked": ["out/a.csv", "out/b.csv"],
		"total_created_untracked": 3, "deleted_untracked": ["tmp.txt"], "total_deleted_untracked": 1})
	assert run([build])[1].split()[5] == "5"
	out = run([build], "--expanded")
	assert "\tfiles: 3 created, 1 modified, 1 deleted" in out
	assert ["\t\tcreated  out/a.csv", "\t\tcreated  out/b.csv", "\t\t... 1 more created"] == [r for r in out if "created" in r and "files:" not in r]
	assert "\t\tdeleted  tmp.txt" in out


def test_cycles_self_parents_and_duplicate_ids_lose_no_command(run):
	records = [
		new("a", "end", "10:00:00", ["bash", "-c", "first"], parent="b"),
		new("b", "end", "10:00:01", ["bash", "-c", "second"], parent="a"),
		new("s", "end", "10:00:02", ["bash", "-c", "self"], parent="s"),
		new("d", "end", "10:00:03", ["bash", "-c", "one"]),
		new("d", "end", "10:00:04", ["bash", "-c", "two"]),
	]
	out = run(records)
	assert sorted(rows_of(out)) == ["first", "one", "self", "two"]
	assert "\t\t#1.1  ok  -  second" in run(records, "--expanded")
	assert "\tcommand_id: d (record 2 with this id)" in run(records, "--verbose")


def test_malformed_fields_do_not_crash_any_view(run, tmp_path):
	broken = [
		{"command_id": "x", "argv": 5},
		{"command_id": ["a"], "argv": "ls -la /tmp", "monitors": [1]},
		{"command_id": "t", "argv": ["bash", "-c", "t"], "monitors": {"timing": "s", "file_snapshot": {"created": 5, "total_created": "3"}}},
		{"command_id": "n", "argv": ["bash", "-c", "n"], "exit_code": "0", "stdout": "s", "orphans": 5, "monitors": {"timing": {"started_at": 7, "ended_at": 5, "duration_ms": float("nan")}}},
		{"command_id": "i", "argv": ["bash", "-c", "i"], "monitors": {"timing": {"started_at": "2026-11-25T03:00:00+00:00", "duration_ms": 1e300}}},
		{"command_id": "p", "argv": ["bash", "-c", "p"], "stdout": {"path": "../../../../etc/hostname"}},
		{"command_id": "deep", "argv": ["bash", "-c", "deep"], "x": json.loads("[" * 5000 + "]" * 5000) if False else None},
	]
	deep = {"command_id": "z", "argv": ["bash", "-c", "z"]}
	node = deep
	for _ in range(3000):
		node["a"] = {}
		node = node["a"]
	for mode in ("--compact", "--expanded", "--verbose"):
		out = run(broken + [deep], mode)
		assert out
	assert "ls -la /tmp" in rows_of(run(broken))
	assert run(broken)[4].split()[1:4] == ["-", "ok", "0"]
	assert any("outside the monitor folder, not read" in row for row in run(broken, "--verbose"))


def test_a_long_chain_of_commands_splits_in_linear_time(run):
	import time
	start = time.monotonic()
	run([record("l", "03:00:00", ["bash", "-c", " && ".join(["a"] * 100_000)], 5)], "--expanded")
	assert time.monotonic() - start < 5


def test_width_below_four_is_rejected(tmp_path):
	(tmp_path / "commands.jsonl").write_text("")
	with pytest.raises(SystemExit) as exit:
		command_view.main([str(tmp_path), "--width", "0"])
	assert exit.value.code == 2


def test_a_reader_that_stops_early_ends_the_output_quietly(tmp_path):
	import subprocess
	(tmp_path / "commands.jsonl").write_text("".join(json.dumps(record(str(i), "03:00:00", ["bash", "-c", f"echo {i}"], 5)) + "\n" for i in range(20000)))
	script = Path(command_view.__file__)
	p = subprocess.run(f"{sys.executable} {script} {tmp_path} --verbose | head -1", shell=True, capture_output=True, text=True)
	assert p.stdout.strip() == "=" * 79 and p.stderr == ""
	p = subprocess.run(["bash", "-o", "pipefail", "-c", f"{sys.executable} {script} {tmp_path} --verbose | head -1 > /dev/null"], capture_output=True)
	assert p.returncode == 0
