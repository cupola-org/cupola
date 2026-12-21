#!/usr/bin/env python3
"""Prints the eBPF recorder's raw record of a run (monitor file_events.raw.tsv) as a compact table, an expanded view per process or a verbose view."""

import argparse
import json
import os
import shutil
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

LOG = "file_events.raw.tsv"
# Each line is a kind, then these fields, tab-separated; a path comes last and may hold a tab.
OPEN = ("ns", "host pid", "container pid", "process start ns", "path")
FIELDS = {
	"clock": ("wall ns", "monotonic ns"),
	"mode": ("mode", "map cap"),
	"open_read": OPEN,
	"open_write": OPEN,
	"open_exec": OPEN,
	"repeat": ("first ns", "container pid", "process start ns", "repeats", "last ns"),
	"fork": (
		"ns",
		*("parent host pid", "parent container pid", "parent start ns"),
		*("child host pid", "child container pid", "child start ns"),
	),
	"capped": ("map cap",),
	"lost": ("count",),
}
TEXT = ("mode", "path")
TYPES = {"open_read": "read", "open_write": "write", "open_exec": "exec", "fork": "fork"}
READ = "read"
PATH_WIDTH = 80
MIN_WIDTH = 4
COLUMNS = (
	("#", 5, ">"),
	("TIME", 12, "<"),
	("TYPE", 5, "<"),
	("PID", 7, "<"),
	("PROGRAM", 10, "<"),
)
GROUP_ORDER = ("write", "exec", "read", "fork")
READ_ROWS = 10
RULE_WIDTH = 79


# -- reading -----------------------------------------------------------------


def fields_of(raw):
	"""(kind, named fields) of a line the recorder writes, or None."""
	kind = raw.split("\t", 1)[0]
	names = FIELDS.get(kind)
	if names is None:
		return None
	values = raw.split("\t", len(names))[1:]
	if len(values) != len(names):
		return None
	try:
		return kind, {n: v if n in TEXT else int(v) for n, v in zip(names, values, strict=True)}
	except ValueError:
		return None


def load(path):
	"""(clock, mode, capped and lost lines, events in time order, lines that are none of these), with line numbers."""
	meta, events, repeats, other = [], [], {}, []
	for number, raw in enumerate(
		path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
	):
		parsed = fields_of(raw)
		if parsed is None:
			if raw.strip():
				other.append((number, raw))
			continue
		kind, f = parsed
		e = {"line": number, "kind": kind, "f": f}
		if kind == "repeat":
			# Its first ns, pid and start are those of the printed open it follows.
			repeats[(f["first ns"], f["container pid"], f["process start ns"])] = {
				"line": number,
				"raw": raw,
				**f,
			}
		elif kind == "fork":
			# A fork is an event of the parent; the child is what it made.
			e["key"], e["child"] = (
				(f["parent container pid"], f["parent start ns"]),
				(f["child container pid"], f["child start ns"]),
			)
			events.append({**e, "what": f"pid {e['child'][0]}"})
		elif kind in TYPES:
			events.append(
				{**e, "key": (f["container pid"], f["process start ns"]), "what": f["path"]}
			)
		else:
			meta.append((number, kind, f))
	start = next((f for _, kind, f in meta if kind == "clock"), None)
	events.sort(key=lambda e: (e["f"]["ns"], e["line"]))
	# The program each process last ran, by then, and the fork that made it.
	running, parent = {}, {}
	for i, e in enumerate(events, 1):
		e["n"], e["type"], e["t"] = i, TYPES[e["kind"]], wall(start, e["f"]["ns"])
		if e["type"] == "exec":
			running[e["key"]] = e["what"]
		e["program"], e["parent"] = running.get(e["key"]), parent.get(e["key"])
		if e["type"] == "fork":
			running[e["child"]], parent[e["child"]] = e["program"], e
		opened = e["type"] in ("read", "write")
		e["repeat"] = repeats.pop((e["f"]["ns"], *e["key"]), None) if opened else None
		if e["repeat"]:
			e["repeat"]["last"] = wall(start, e["repeat"]["last ns"])
	# A repeat whose open is not in the record (lost) is shown as a line that is no event.
	return meta, events, sorted(other + [(r["line"], r["raw"]) for r in repeats.values()])


def wall(start, ns):
	"""Wall time in seconds of a monotonic ns, from the clock line."""
	return (start["wall ns"] + ns - start["monotonic ns"]) / 1e9 if start else None


def groups(events):
	"""Events per process (container pid, start), in the order each first appears."""
	out = {}
	for e in events:
		out.setdefault(e["key"], []).append(e)
	return out


# -- formatting --------------------------------------------------------------


def clock(t, ms=True):
	if t is None:
		return "-"
	try:
		when = datetime.fromtimestamp(t, timezone.utc)
	except (OverflowError, OSError, ValueError):
		return "-"
	return when.strftime("%H:%M:%S.%f")[:12] if ms else when.strftime("%H:%M:%S")


def cut(text, width):
	return text if len(text) <= width else text[: max(width - 3, 0)] + "..."


def flat(text):
	"""One line: control characters, such as a tab or newline in a path, shown escaped."""
	return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(text))


def block(text, depth, width):
	rows = str(text).rstrip("\n").split("\n")
	room = max(width - 8 * depth, 20)
	return [
		"\t" * depth + part
		for row in rows
		for part in (textwrap.wrap(row, room, break_on_hyphens=False) or [""])
	]


def summary(meta, events, other):
	"""The closing line: how many events, the recorder's mode, whether its map filled, and what it lost."""
	found = {kind: f for _, kind, f in meta}
	mode = found.get("mode")
	forks = sum(e["type"] == "fork" for e in events)
	parts = [
		f"{len(events) - forks} file events, {forks} forks",
		f"mode {flat(mode['mode'])}, map cap {mode['map cap']}" if mode else "no mode line",
	]
	if "capped" in found:
		parts.append("the map filled, so later repeats were printed again")
	lost = [f["count"] for _, kind, f in meta if kind == "lost"]
	if not lost:
		parts.append("no lost line, so the record may be cut short")
	else:
		parts.append(f"{sum(lost)} lost" + (", so the trace is incomplete" if sum(lost) else ""))
	if other:
		parts.append(f"{len(other)} lines that are no event")
	return "; ".join(parts)


def compact(meta, events, other, width):
	yield "  ".join(f"{name:{align}{size}}" for name, size, align in COLUMNS) + "  PATH"
	for e in events:
		program = cut(flat(e["program"].rsplit("/", 1)[-1]), 10) if e["program"] else "-"
		cells = (e["n"], clock(e["t"]), e["type"], e["key"][0], program)
		row = "  ".join(
			f"{str(v):{align}{size}}" for v, (_, size, align) in zip(cells, COLUMNS, strict=True)
		)
		yield f"{row}  {cut(flat(e['what']), width)}{repeated(e)}"
	yield summary(meta, events, other)


def repeated(e):
	"""The repeat row of a printed open, if its process opened the file again."""
	r = e["repeat"]
	return f"  (+{plural(r['repeats'], 'repeat')}, last {clock(r['last'])})" if r else ""


def plural(count, word):
	return f"{count} {word}" + ("" if count == 1 else "s")


def headline(key, group):
	times = [e["t"] for e in group if e["t"] is not None]
	span = f"{clock(min(times), False)} -> {clock(max(times), False)}" if times else "-"
	tally = "  ".join(plural(sum(e["type"] == k for e in group), k) for k in GROUP_ORDER)
	return f"pid {key[0]}{program_of(group[-1])}{child_of(group[-1]['parent'])}  {span}  {tally}"


def program_of(e):
	return f" {flat(e['program'])}" if e["program"] else ""


def child_of(fork):
	return f", child of pid {fork['key'][0]}{program_of(fork)}" if fork else ""


def expanded(meta, events, other, width):
	for i, (key, group) in enumerate(groups(events).items()):
		if i:
			yield ""
		yield headline(key, group)
		for k in GROUP_ORDER:
			rows = [e for e in group if e["type"] == k]
			if not rows:
				continue
			yield f"\t{k}s ({len(rows)})"
			# Reads are mostly sources and configuration; the first ones say enough here.
			shown = rows[:READ_ROWS] if k == READ else rows
			for e in shown:
				yield cut(
					f"\t\t#{e['n']}  {clock(e['t'])}  {flat(e['what'])}{repeated(e)}",
					8 * 2 + width + 40,
				)
			if len(rows) > len(shown):
				yield f"\t\t... {len(rows) - len(shown)} more reads"
	if events:
		yield ""
	yield summary(meta, events, other)


def verbose(meta, events, other, width):
	rule = "=" * min(width, RULE_WIDTH)
	for number, kind, f in meta:
		yield f"--- line {number}  {kind}"
		for name, value in f.items():
			yield from block(f"{name}: {flat(value)}", 1, width)
	for key, group in groups(events).items():
		yield rule
		yield headline(key, group)
		for e in group:
			yield f"\t#{e['n']}  line {e['line']}  {e['kind']}"
			for name, value in e["f"].items():
				note = f"  ({clock(e['t'])})" if name == "ns" else ""
				yield from block(f"{name}: {flat(value)}{note}", 2, width)
			if r := e["repeat"]:
				yield f"\t\trepeats: {r['repeats']}  (line {r['line']})"
				yield f"\t\tlast ns: {r['last ns']}  ({clock(r['last'])})"
	for number, raw in other:
		yield f"--- line {number}  not an event"
		yield from block(flat(raw), 1, width)
	if events:
		yield rule
	yield summary(meta, events, other)


VIEWS = {"compact": compact, "expanded": expanded, "verbose": verbose}


def recorded_logs(run_dir):
	"""The records a run's result.jsonl names, its raw_path, then <case>/monitor/<run_token>/file_events.raw.tsv."""
	try:
		rows = (run_dir / "result.jsonl").read_text(encoding="utf-8").splitlines()
		monitor = json.loads(rows[-1]).get("command_monitor") if rows else None
	except (OSError, ValueError, AttributeError, RecursionError):
		return []
	monitor = monitor if isinstance(monitor, dict) else {}
	events = monitor.get("file_events")
	raw = events.get("raw_path") if isinstance(events, dict) else None
	token = monitor.get("run_token")
	logs = [Path(raw)] if isinstance(raw, str) and raw else []
	if isinstance(token, str) and token and Path(token).name == token:
		logs.append(run_dir.parent / "monitor" / token / LOG)
	return logs


def find_log(path):
	"""file_events.raw.tsv itself, the one in a monitor folder or next to a run folder, or the one a run's result names."""
	if path.is_file():
		return path
	for candidate in (
		path / LOG,
		path / "monitor" / LOG,
		path.parent / "monitor" / LOG,
		*recorded_logs(path),
	):
		if candidate.is_file():
			return candidate
	return None


def width_arg(text):
	value = int(text)
	if value < MIN_WIDTH:
		raise argparse.ArgumentTypeError(f"must be at least {MIN_WIDTH}")
	return value


def emit(rows):
	"""Prints the rows; a reader that stops early (| head) ends the output quietly."""
	try:
		for row in rows:
			sys.stdout.write(row + "\n")
		sys.stdout.flush()
	except BrokenPipeError:
		os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
		sys.exit(0)


def main(argv=None):
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("path", help=f"a monitor {LOG} file, its monitor folder, or a run folder")
	group = parser.add_mutually_exclusive_group()
	for mode in VIEWS:
		group.add_argument(f"--{mode}", action="store_const", dest="mode", const=mode)
	parser.add_argument(
		"--width",
		type=width_arg,
		default=PATH_WIDTH,
		help=f"characters of path in --compact (default {PATH_WIDTH})",
	)
	args = parser.parse_args(argv)
	path = Path(args.path).expanduser()
	log = find_log(path)
	if log is None:
		sys.exit(f"ebpf_events_view: no {LOG} at {path}")
	mode = args.mode or "compact"
	width = (
		args.width if mode == "compact" else max(shutil.get_terminal_size((120, 24)).columns, 40)
	)
	emit(VIEWS[mode](*load(log), width))


if __name__ == "__main__":
	main()
