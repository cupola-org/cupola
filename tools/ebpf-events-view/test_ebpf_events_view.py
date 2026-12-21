"""Tests that ebpf_events_view prints the eBPF recorder's raw record in each view."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import ebpf_events_view  # noqa: E402

HEADER = "    #  TIME          TYPE   PID      PROGRAM     PATH"
WALL = 1795168800_000_000_000  # 2026-11-20T10:00:00Z, when the recorder started
MONO = 7_000_000_000  # the monotonic clock then
# (container pid, host pid, process start ns): node started before the recorder.
NODE, BASH, MAKE = (7, 31007, 1_500_000_000), (40, 31040, 7_400_000_000), (41, 31041, 7_900_000_000)


def line(*fields):
	return "\t".join(str(f) for f in fields) + "\n"


def ns(dt):
	"""Monotonic ns, dt seconds after the recorder started."""
	return MONO + round(dt * 1e9)


def opened(kind, dt, process, path):
	pid, host, start = process
	return line(kind, ns(dt), host, pid, start, path)


START = line("clock", WALL, MONO) + line("mode", "filtered", 500000)
EVENTS = "".join(
	[
		opened("open_write", 0.2, NODE, "/repo/notes.md"),
		opened("open_exec", 0.5, BASH, "/bin/bash"),
		opened("open_read", 0.6, BASH, "/repo/Makefile"),
		opened("open_exec", 1.1, MAKE, "/usr/bin/make"),
		opened("open_write", 1.25, MAKE, "/repo/build/a.o"),
		# Per-CPU buffers can print a later event first.
		opened("open_write", 3.0, BASH, "/tmp/out\ttab.txt"),
		opened("open_read", 2.0, MAKE, "/repo/src/a.c"),
	]
)
RAW = START + EVENTS + line("lost", 0)
SUB = (42, 31042, 9_300_000_000)  # a subshell of bash: it forks and runs no program


def forked(dt, parent, child):
	return line("fork", ns(dt), parent[1], parent[0], parent[2], child[1], child[0], child[2])


FORKS = (
	forked(0.4, NODE, BASH)
	+ forked(1.0, BASH, MAKE)
	+ forked(2.4, BASH, SUB)
	+ opened("open_write", 2.5, SUB, "/repo/log.txt")
)


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
	monkeypatch.setenv("COLUMNS", "200")

	def run(raw, *args, target=None):
		log = tmp_path / "file_events.raw.tsv"
		log.write_text(raw)
		ebpf_events_view.main([str(target or log), *args])
		return capsys.readouterr().out.splitlines()

	return run


def test_compact_is_the_default_and_lists_events_in_time_order(run):
	assert (
		run(RAW)
		== run(RAW, "--compact")
		== [
			HEADER,
			"    1  10:00:00.200  write  7        -           /repo/notes.md",
			"    2  10:00:00.500  exec   40       bash        /bin/bash",
			"    3  10:00:00.600  read   40       bash        /repo/Makefile",
			"    4  10:00:01.100  exec   41       make        /usr/bin/make",
			"    5  10:00:01.250  write  41       make        /repo/build/a.o",
			"    6  10:00:02.000  read   41       make        /repo/src/a.c",
			"    7  10:00:03.000  write  40       bash        /tmp/out\\ttab.txt",
			"7 file events, 0 forks; mode filtered, map cap 500000; 0 lost",
		]
	)


def test_each_event_shows_the_program_its_process_last_ran(run):
	chain = opened("open_exec", 4.0, BASH, "/usr/local/bin/python3.12-dbg") + opened(
		"open_read", 4.1, BASH, "/repo/x.py"
	)
	out = run(RAW + chain)
	assert [row[37:49] for row in out[8:10]] == ["python3...  ", "python3...  "]
	assert out[3][37:49] == "bash        "
	assert (
		"pid 40 /usr/local/bin/python3.12-dbg  10:00:00 -> 10:00:04  1 write  2 execs  2 reads  0 forks"
		in run(RAW + chain, "--expanded")
	)


def test_forks_are_listed_and_name_each_process_parent(run):
	out = run(RAW + FORKS)
	assert out[2] == "    2  10:00:00.400  fork   7        -           pid 40"
	assert out[5] == "    5  10:00:01.000  fork   40       bash        pid 41"
	# A subshell runs its parent's program.
	assert out[10] == "   10  10:00:02.500  write  42       bash        /repo/log.txt"
	assert out[-1] == "8 file events, 3 forks; mode filtered, map cap 500000; 0 lost"
	out = run(RAW + FORKS, "--expanded")
	assert (
		"pid 40 /bin/bash, child of pid 7  10:00:00 -> 10:00:03  1 write  1 exec  1 read  2 forks"
		in out
	)
	assert (
		"pid 41 /usr/bin/make, child of pid 40 /bin/bash  10:00:01 -> 10:00:02  1 write  1 exec  1 read  0 forks"
		in out
	)
	forks = out.index("\tforks (2)")
	assert out[forks + 1 : forks + 3] == [
		"\t\t#5  10:00:01.000  pid 41",
		"\t\t#9  10:00:02.400  pid 42",
	]
	out = run(RAW + FORKS, "--verbose")
	fork = out.index("\t#5  line 12  fork")
	assert out[fork + 1 : fork + 8] == [
		f"\t\tns: {ns(1.0)}  (10:00:01.000)",
		"\t\tparent host pid: 31040",
		"\t\tparent container pid: 40",
		"\t\tparent start ns: 7400000000",
		"\t\tchild host pid: 31041",
		"\t\tchild container pid: 41",
		"\t\tchild start ns: 7900000000",
	]


def test_repeats_are_shown_next_to_the_open_they_follow(run):
	# make read a.c three more times; a repeat of no printed open (its open was lost) is no event.
	repeats = (
		line("repeat", ns(2.0), 41, MAKE[2], 3, ns(4.5))
		+ line("repeat", ns(9), 41, MAKE[2], 2, ns(9.5))
		+ line("repeat", ns(1.25), 41, MAKE[2], 1, ns(1.5))
	)
	raw = START + EVENTS + repeats + line("lost", 1)
	out = run(raw)
	assert out[5].endswith("/repo/build/a.o  (+1 repeat, last 10:00:01.500)")
	assert (
		out[6]
		== "    6  10:00:02.000  read   41       make        /repo/src/a.c  (+3 repeats, last 10:00:04.500)"
	)
	assert (
		out[-1]
		== "7 file events, 0 forks; mode filtered, map cap 500000; 1 lost, so the trace is incomplete; 1 lines that are no event"
	)
	assert "\t\t#6  10:00:02.000  /repo/src/a.c  (+3 repeats, last 10:00:04.500)" in run(
		raw, "--expanded"
	)
	out = run(raw, "--verbose")
	read = out.index("\t#6  line 9  open_read")
	assert out[read + 6 : read + 8] == [
		"\t\trepeats: 3  (line 10)",
		f"\t\tlast ns: {ns(4.5)}  (10:00:04.500)",
	]
	assert (
		out[out.index("--- line 11  not an event") + 1]
		== f"\trepeat\\t{ns(9)}\\t41\\t7900000000\\t2\\t{ns(9.5)}"
	)


def test_the_footer_says_the_mode_a_full_map_and_lost_or_missing_counts(run):
	out = run(
		START.replace("filtered", "all")
		+ opened("open_read", 0, BASH, "/a/very/long/path/to/some/file.txt")
		+ line("capped", 500000)
		+ line("lost", 3),
		"--width",
		"12",
	)
	assert out[1].endswith("  /a/very/l...")
	assert (
		out[-1]
		== "1 file events, 0 forks; mode all, map cap 500000; the map filled, so later repeats were printed again; 3 lost, so the trace is incomplete"
	)
	assert (
		run(EVENTS)[-1]
		== "7 file events, 0 forks; no mode line; no lost line, so the record may be cut short"
	)


def test_expanded_groups_events_by_process_and_folds_reads(run):
	reads = "".join(
		opened("open_read", 1.3 + 0.01 * i, MAKE, f"/repo/src/{i}.c") for i in range(12)
	)
	out = run(RAW + reads, "--expanded")
	assert out[:3] == [
		"pid 7  10:00:00 -> 10:00:00  1 write  0 execs  0 reads  0 forks",
		"\twrites (1)",
		"\t\t#1  10:00:00.200  /repo/notes.md",
	]
	make = out.index(
		"pid 41 /usr/bin/make  10:00:01 -> 10:00:02  1 write  1 exec  13 reads  0 forks"
	)
	assert out[make + 1 : make + 5] == [
		"\twrites (1)",
		"\t\t#5  10:00:01.250  /repo/build/a.o",
		"\texecs (1)",
		"\t\t#4  10:00:01.100  /usr/bin/make",
	]
	assert "\treads (13)" in out[make:] and "\t\t... 3 more reads" in out[make:]
	assert out[-1] == "19 file events, 0 forks; mode filtered, map cap 500000; 0 lost"


def test_verbose_prints_every_field_of_every_line(run):
	out = run(RAW + "not a record\n", "--verbose")
	assert out[:6] == [
		"--- line 1  clock",
		f"\twall ns: {WALL}",
		f"\tmonotonic ns: {MONO}",
		"--- line 2  mode",
		"\tmode: filtered",
		"\tmap cap: 500000",
	]
	start = out.index("\t#2  line 4  open_exec")
	assert out[start : start + 6] == [
		"\t#2  line 4  open_exec",
		f"\t\tns: {ns(0.5)}  (10:00:00.500)",
		"\t\thost pid: 31040",
		"\t\tcontainer pid: 40",
		"\t\tprocess start ns: 7400000000",
		"\t\tpath: /bin/bash",
	]
	assert "\t\tpath: /tmp/out\\ttab.txt" in out
	assert ["--- line 10  lost", "\tcount: 0"] == out[out.index("--- line 10  lost") :][:2]
	assert "--- line 11  not an event" in out and "\tnot a record" in out
	assert (
		out[-1]
		== "7 file events, 0 forks; mode filtered, map cap 500000; 0 lost; 1 lines that are no event"
	)


def test_a_monitor_folder_or_the_run_folder_next_to_it_finds_the_record(run, tmp_path):
	direct = run(RAW)
	assert run(RAW, target=tmp_path) == direct
	(tmp_path / "case" / "monitor").mkdir(parents=True)
	(tmp_path / "case" / "monitor" / "file_events.raw.tsv").write_text(
		START + opened("open_read", 0, BASH, "/x")
	)
	(tmp_path / "case" / "run").mkdir()
	assert run(RAW, target=tmp_path / "case" / "run")[1].endswith("  /x")


def test_a_run_folder_finds_the_record_its_result_names_under_the_case_monitor_folder(
	run, tmp_path
):
	"""Cupola writes <case>/<stamp>/result.jsonl and the record to <case>/monitor/<run_token>/."""
	direct = run(RAW)
	monitor = tmp_path / "case" / "monitor" / "9f2c1ab4"
	monitor.mkdir(parents=True)
	(tmp_path / "file_events.raw.tsv").rename(monitor / "file_events.raw.tsv")
	stamp = tmp_path / "case" / "2026-12-20_18-29-01_205487"
	stamp.mkdir()
	# The raw_path the run recorded is gone once the runs are copied elsewhere, and the token still finds it.
	events = {"status": "recorded", "raw_path": "/moved/file_events.raw.tsv"}
	result = {"id": "case", "command_monitor": {"run_token": "9f2c1ab4", "file_events": events}}
	(stamp / "result.jsonl").write_text(json.dumps(result) + "\n")
	assert run(RAW, target=stamp) == direct
	(stamp / "result.jsonl").write_text('{"command_monitor": []}\n')
	with pytest.raises(SystemExit):
		ebpf_events_view.main([str(stamp)])


def test_malformed_lines_do_not_crash_any_view(run):
	raw = "".join(
		[
			line("mode", "filtered"),
			line("open_read", "soon", 1, 2, 3, "/a"),
			line("open_write", 1, 2, 3),
			line("lost", "x"),
			line("clock", 5),
			"\x00\xff garbage\n",
			line("open_read", 9, 31040, 40, 7, "/x"),
			"",
		]
	)
	for mode in ("--compact", "--expanded", "--verbose"):
		assert run(raw, mode)
	out = run(raw)
	assert out[1] == "    1  -             read   40       -           /x"
	assert (
		out[-1]
		== "1 file events, 0 forks; no mode line; no lost line, so the record may be cut short; 6 lines that are no event"
	)


def test_a_missing_record_and_a_width_below_four_are_errors(tmp_path):
	with pytest.raises(SystemExit) as exit:
		ebpf_events_view.main([str(tmp_path / "nowhere")])
	assert exit.value.code == f"ebpf_events_view: no file_events.raw.tsv at {tmp_path / 'nowhere'}"
	(tmp_path / "file_events.raw.tsv").write_text("")
	with pytest.raises(SystemExit) as exit:
		ebpf_events_view.main([str(tmp_path), "--width", "3"])
	assert exit.value.code == 2


def test_a_reader_that_stops_early_ends_the_output_quietly(tmp_path):
	(tmp_path / "file_events.raw.tsv").write_text(
		START + "".join(opened("open_read", i / 1000, BASH, f"/lib/{i}") for i in range(50000))
	)
	script = Path(ebpf_events_view.__file__)
	p = subprocess.run(
		[
			"bash",
			"-o",
			"pipefail",
			"-c",
			f"{sys.executable} {script} {tmp_path} --verbose | head -1",
		],
		capture_output=True,
		text=True,
	)
	assert p.returncode == 0 and p.stderr == "" and p.stdout.startswith("---")
