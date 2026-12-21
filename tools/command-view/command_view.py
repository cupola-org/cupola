#!/usr/bin/env python3
"""Prints the shell commands an agent ran (monitor commands.jsonl) as a compact table, an expanded view or a verbose view."""

import argparse
import json
import math
import os
import re
import shlex
import shutil
import sys
import textwrap
from datetime import datetime
from pathlib import Path

LOG = "commands.jsonl"
SHELLS = ("sh", "bash", "dash", "bash.real")
# Claude Code: [source <snapshot> ... &&] [shopt -u extglob ... &&] [{ unalias ...; } ... &&] eval '<command>' < /dev/null && pwd -P >| /tmp/claude-...-cwd
CLAUDE_WRAPPER = re.compile(
	r"^(?:source \S+ [^\n]*? && |shopt -u extglob 2>/dev/null \|\| true && |\{ [^\n]*?\} >/dev/null 2>&1 \|\| true && )*eval (.*?)(?: < /dev/null)? && pwd -P >\| /tmp/claude-\w+-cwd$", re.DOTALL)
# Codex: snapshot variable overrides, then exec '/bin/bash' -c '<command>' (the first exec after them)
CODEX_MARK = "__CODEX_SNAPSHOT_"
CODEX_WRAPPER = re.compile(r"__CODEX_SNAPSHOT_.*?\nexec (.*)$", re.DOTALL)
# ZCode: . '<snapshot>' 2>/dev/null || true, . '<startup>', the command, then (unless backgrounded) its status and cwd lines
ZCODE_WRAPPER = re.compile(r"^\. '[^']*/shell-snapshots/[^']*' 2>/dev/null \|\| true\n(?:\. '[^']*'\n)*(.*?)(?:\n__zcode_status=\$\?\n.*)?$", re.DOTALL)
# Harness probe, Claude's env check and login-shell snapshot, Codex's snapshot write and check
SETUP = re.compile(r"^(echo SHELL_CHECK_OK|env|SNAPSHOT_FILE=.*|set -e; \. \S+/shell_snapshots/\S+|.*echo '# Snapshot file'.*)$", re.DOTALL)
COMMAND_WIDTH = 80
MIN_WIDTH = 4
COLUMNS = (("#", 4, ">"), ("START", 8, "<"), ("STATUS", 6, "<"), ("EXIT", 5, "<"), ("TIME", 7, "<"), ("FILES", 5, "<"), ("NESTED", 6, "<"))
FILE_KINDS = ("created", "modified", "deleted")
OUTPUT_LINES = 2
NESTED_ROWS, FILE_ROWS = 20, 10
RULE_WIDTH = 79
# A Codex exec record may end a fraction of a millisecond after its wrapper's rounded end.
PAIR_SLOP_S = 0.005
MAX_DEPTH = 50
MAX_SECONDS = 100 * 365 * 86400


# -- values read from the log ------------------------------------------------


def as_dict(value):
	return value if isinstance(value, dict) else {}


def as_list(value):
	return value if isinstance(value, list) else []


def as_str(value):
	return value if isinstance(value, str) else None


def number(value):
	"""A finite number, from a number or a numeric string, or None."""
	if isinstance(value, bool):
		return None
	if isinstance(value, str):
		try:
			value = float(value)
		except ValueError:
			return None
	return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def ident(value):
	"""An id as a hashable string, whatever JSON type the log gave it."""
	if value is None or isinstance(value, bool):
		return None
	if isinstance(value, (str, int)):
		return str(value)
	try:
		return json.dumps(value, sort_keys=True)
	except (TypeError, ValueError, RecursionError):
		return f"<{type(value).__name__}>"


def timing(r):
	return as_dict(as_dict(r.get("monitors")).get("timing"))


def started_at(r):
	return as_str(timing(r).get("started_at")) or ""


def script_of(argv):
	"""The -c script of a shell argv, or None."""
	if not isinstance(argv, list):
		return argv if isinstance(argv, str) else None
	words = [str(a) for a in argv]
	if not words or Path(words[0]).name not in SHELLS:
		return None
	flag = next((i for i, a in enumerate(words[1:], 1) if re.fullmatch(r"-\w*c\w*", a)), None)
	return next((a for a in words[flag + 1:] if not a.startswith("-")), None) if flag else None


def shell_command(argv):
	"""The command a record ran: a shell's -c string, unwrapped, or else its argv."""
	if isinstance(argv, str):
		return unwrap(argv)
	if not isinstance(argv, list):
		return "" if argv is None else json.dumps(argv, ensure_ascii=False) if not isinstance(argv, dict) else " ".join(map(str, argv.values()))
	words = [str(a) for a in argv]
	script = script_of(words)
	if script is not None:
		return unwrap(script)
	if words and Path(words[0]).name in SHELLS and len(words) > 1 and not words[1].startswith("-"):
		words = words[1:]  # a script run by its interpreter
	return shlex.join(words)


def unwrap(text):
	if text.startswith(". '") and (match := ZCODE_WRAPPER.match(text)):
		return match.group(1)
	if text.endswith("-cwd") and "eval " in text and (match := CLAUDE_WRAPPER.match(text)):
		try:
			return " ".join(shlex.split(match.group(1)))
		except ValueError:
			return text
	if CODEX_MARK in text and (match := CODEX_WRAPPER.search(text)):
		try:
			return shell_command(shlex.split(match.group(1)))
		except ValueError:
			return text
	return text


# -- reading -----------------------------------------------------------------


def load(path):
	"""One entry per command: its end record laid over its start record, with the raw lines kept.

	A second start or end record for an id that already has one starts a new entry, so duplicate ids
	are kept apart rather than merged."""
	entries, latest = [], {}
	for number_, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
		try:
			record = json.loads(raw)
		except (ValueError, RecursionError):
			continue
		if not isinstance(record, dict):
			continue
		cid = ident(record.get("command_id")) or f"line-{number_}"
		is_start = record.get("event") == "start"
		entry = latest.get(cid)
		if entry is None or entry["started" if is_start else "ended"]:
			entry = {"id": cid, "r": {}, "lines": [], "started": False, "ended": False,
				"copy": 0 if entry is None else entry["copy"] + 1, "kids": [], "merged": []}
			latest[cid] = entry
			entries.append(entry)
		entry["lines"].append((number_, record))
		if is_start:
			entry["started"] = True
			entry["r"] = {**record, **entry["r"]} if entry["ended"] else {**entry["r"], **record}
		else:  # an end record, or a record of the format that writes only one line per command
			entry["ended"] = True
			entry["r"] = {**entry["r"], **record}
	for entry in entries:
		entry["cmd"] = shell_command(entry["r"].get("argv"))
		script = script_of(entry["r"].get("argv"))
		entry["wrapper"] = bool(script and CODEX_MARK in script and CODEX_WRAPPER.search(script))
	# Records are written as commands finish, so children come before parents.
	entries.sort(key=lambda e: started_at(e["r"]))
	return entries


def window(r):
	"""A command's start and end, in seconds, or None when the record lacks its timing."""
	try:
		start = datetime.fromisoformat(started_at(r)).timestamp()
	except ValueError:
		return None
	ms = number(timing(r).get("duration_ms"))
	return start, start + (ms / 1000 if ms is not None else 0)


def pair_codex(entries):
	"""For a trace without parent links, nests each Codex exec record in the wrapper that ran it: the open
	wrapper whose command is the same and whose run contains this one. Other commands stay top-level,
	since agents that run commands in parallel make a guess from timing alone unreliable."""
	wrappers = {}
	for e in entries:
		span = window(e["r"])
		if e["wrapper"]:
			if span is not None:
				wrappers.setdefault(e["cmd"], []).append((span, e))
			continue
		if span is None:
			continue
		candidates = [(s, w) for s, w in wrappers.get(e["cmd"], ())
			if not w.get("paired") and s[0] <= span[0] + PAIR_SLOP_S and span[1] <= s[1] + PAIR_SLOP_S]
		if candidates:
			_, wrapper = max(candidates, key=lambda c: c[0][0])
			wrapper["paired"] = True
			e["parent"] = wrapper
			e["inferred"] = True


def tree(entries):
	"""Top-level commands with their nested commands, numbered #n, #n.k, ...; setup commands are left unnumbered.

	A Codex wrapper and the exec record of its own command are one command; the exec record is kept under
	the wrapper as merged. A command whose parent links form a cycle is shown at the top level."""
	by_id = {}
	for e in entries:
		by_id[e["id"]] = e
	linked = any("parent_command_id" in e["r"] or "parent_link" in e["r"] for e in entries)
	if not linked:
		pair_codex(entries)
	else:
		for e in entries:
			parent = by_id.get(ident(e["r"].get("parent_command_id")))
			if parent is not None and parent is not e:
				e["parent"] = parent
	for e in entries:
		if e.get("parent") is not None:
			e["parent"]["kids"].append(e)
	# Fold each wrapper's exec record into the wrapper; the exec record's children move up to it.
	for e in entries:
		parent = e.get("parent")
		if parent is not None and parent["wrapper"] and e["cmd"] == parent["cmd"] and not e["wrapper"]:
			parent["merged"].append(e)
			parent["kids"] = [k for k in parent["kids"] if k is not e] + e["kids"]
			for k in e["kids"]:
				k["parent"] = parent
			e["kids"], e["folded"] = [], True
	roots = [e for e in entries if e.get("parent") is None and not e.get("folded")]
	seen = set()
	for root in roots:
		for _ in walk(root, seen):
			pass
	for e in entries:  # members of a parent cycle are reached from no root
		if id(e) not in seen and not e.get("folded"):
			# Cut the link into e, so the cycle becomes a chain that starts at e.
			e["parent"]["kids"] = [k for k in e["parent"]["kids"] if k is not e]
			e["cycle"], e["parent"] = True, None
			roots.append(e)
			for _ in walk(e, seen):
				pass
	roots.sort(key=lambda e: started_at(e["r"]))
	number_ = 0
	for root in roots:
		root["setup"] = bool(SETUP.match(root["cmd"]))
		if not root["setup"]:
			number_ += 1
			label(root, str(number_))
	return roots


def label(root, name):
	stack = [(root, name)]
	while stack:
		n, name = stack.pop()
		n["n"] = name
		n.setdefault("setup", False)
		stack.extend((k, f"{name}.{i}") for i, k in reversed(list(enumerate(n["kids"], 1))))


def walk(root, visited=None):
	"""(depth, node) for a node and everything nested in it, depth first, each node once.

	Nodes already in visited are skipped; the nodes walked are added to it."""
	stack = [(0, root)]
	visited = set() if visited is None else visited
	while stack:
		depth, n = stack.pop()
		if id(n) in visited:
			continue
		visited.add(id(n))
		yield depth, n
		stack.extend((depth + 1, k) for k in reversed(n["kids"]))


# -- formatting --------------------------------------------------------------


def exit_code(r):
	value = number(r.get("exit_code"))
	return int(value) if value is not None and value == int(value) else None


def status(r, entry):
	if not entry["ended"]:
		return "open"  # started, but no end record: it outlived the trace
	if r.get("signal") is not None:
		return "signal"
	if r.get("complete") is False or r.get("end_reason") == "broker_shutdown":
		return "cut"
	code = exit_code(r)
	return "?" if code is None else "ok" if code == 0 else "fail"


def exit_text(r):
	signal = r.get("signal")
	if signal is not None:
		return signal if isinstance(signal, str) else f"sig{signal}"
	code = exit_code(r)
	return "-" if code is None else str(code)


def took(r):
	t = timing(r)
	ms = number(t.get("duration_ms"))
	if ms is None:
		try:
			ms = (datetime.fromisoformat(as_str(t.get("ended_at")) or "") - datetime.fromisoformat(started_at(r))).total_seconds() * 1000
		except (TypeError, ValueError):
			return "-"
	s = max(ms, 0) / 1000
	if s > MAX_SECONDS:
		return "-"
	if s < 10:
		return f"{s:.1f}s"
	if s < 60:
		return f"{s:.0f}s"
	minutes, seconds = divmod(int(round(s)), 60)
	if minutes < 60:
		return f"{minutes}m{seconds:02d}s"
	hours, minutes = divmod(minutes, 60)
	return f"{hours}h{minutes:02d}m"


def clock(value):
	return value[11:19] if isinstance(value, str) and len(value) >= 19 else "-"


def snapshot(r):
	snap = as_dict(r.get("monitors")).get("file_snapshot")
	return snap if isinstance(snap, dict) else None


def listed(snap, kind):
	"""(paths, full count) of one kind of change, the files of tracked_files.json first, then the rest from the _untracked list."""
	paths, total = [], 0
	for name in (kind, f"{kind}_untracked"):
		names = [str(p) for p in as_list(snap.get(name))]
		paths += names
		total += max(int(number(snap.get(f"total_{name}")) or 0), len(names))
	return paths, total


def changed(r):
	"""Counts of created, modified and deleted files; None without a file snapshot, or the reason it was skipped."""
	snap = snapshot(r)
	if snap is None:
		return None
	if snap.get("skipped"):
		return str(snap["skipped"])
	return {k: listed(snap, k)[1] for k in FILE_KINDS}


def files_cell(r):
	counts = changed(r)
	if counts is None:
		return "-"
	return "skip" if isinstance(counts, str) else str(sum(counts.values()))


def cut(text, width):
	return text if len(text) <= width else text[: max(width - 3, 0)] + "..."


def flat(text):
	return " ".join(str(text).split())


def block(text, depth, width, limit=None):
	"""Indents text by depth tabs, wrapped to the terminal width, keeping only limit source lines."""
	rows = str(text).rstrip("\n").split("\n")
	room = max(width - 8 * depth, 20)
	wrapped = [part for row in rows for part in (textwrap.wrap(row, room, break_on_hyphens=False) or [""])]
	if limit is not None and len(wrapped) > limit:
		wrapped = wrapped[:limit]
		wrapped[-1] = wrapped[-1].rstrip() + " ..."
	return ["\t" * depth + part for part in wrapped]


def head_tail(text, depth, keep, arrow):
	"""The first and last keep lines of a stream, with the count of the lines between."""
	rows = str(text).rstrip("\n").split("\n")
	if len(rows) > 2 * keep + 1:
		rows = rows[:keep] + [f"... {len(rows) - 2 * keep} more lines ..."] + rows[-keep:]
	return [("\t" * depth + (f"{arrow} " if i == 0 else "   ") + row).rstrip() for i, row in enumerate(rows)]


def split(cmd):
	"""Splits a command at top-level &&, ; and |, or keeps it whole when that is not simple."""
	if "\n" in cmd or "<<" in cmd:
		return [cmd]
	parts, start, depth, quote, i = [], 0, 0, None, 0
	while i < len(cmd):
		c = cmd[i]
		if c == "\\" and quote != "'":
			i += 2
			continue
		if quote:
			quote = None if c == quote else quote
		elif c in "'\"`":
			quote = c
		elif c in "({":
			depth += 1
		elif c in ")}":
			depth -= 1
		elif depth == 0 and c == ";":
			parts.append(cmd[start : i + 1])
			start = i + 1
		elif depth == 0 and (cmd.startswith("&&", i) or (c == "|" and cmd[i - 1 : i] not in "|>" and cmd[i + 1 : i + 2] not in ("|", "&"))):
			parts.append(cmd[start:i])
			start = i
			i += 1 if c == "&" else 0
		i += 1
	if quote or depth:
		return [cmd]
	parts.append(cmd[start:])
	return [p.strip() for p in parts if p.strip()]


def stream(r, name, base):
	"""(text, problem): what a command wrote to stdout or stderr, or why it cannot be shown."""
	path = as_str(as_dict(r.get(name)).get("path"))
	if not path:
		return None, None
	target = (base / path).resolve()
	if not target.is_relative_to(base.resolve()):
		return None, f"outside the monitor folder, not read: {path}"
	try:
		text = target.read_text(encoding="utf-8", errors="replace")
	except OSError:
		return None, f"not found: {path}"
	for value in (v for k, v in os.environ.items() if len(v) >= 8 and any(t in k.upper() for t in ("KEY", "TOKEN", "SECRET"))):
		text = text.replace(value, "[REDACTED]")
	return text.strip("\n"), None


def stream_note(r, name):
	info = as_dict(r.get(name))
	kept, received = number(info.get("bytes_kept")), number(info.get("bytes_received"))
	capture = as_str(info.get("capture")) or ("captured" if info.get("path") else "none")
	note = f"{capture}, {int(received) if received is not None else '?'} bytes"
	return note + (f" ({int(kept)} kept)" if kept is not None and kept != received else "")


def headline(n, verbose=False):
	r = n["r"]
	parts = [f"#{n['n']}" if n.get("n") else "setup", clock(started_at(r)), status(r, n), f"exit {exit_text(r)}", took(r)]
	ended = as_str(timing(r).get("ended_at"))
	if verbose and ended:
		parts[1] = f"{clock(started_at(r))} -> {clock(ended)}"
	return "  ".join(parts)


def compact(nodes, width, base):
	yield "  ".join(f"{name:{align}{size}}" for name, size, align in COLUMNS) + "  COMMAND"
	for n in nodes:
		if n["setup"]:
			continue
		r, nested = n["r"], sum(1 for _ in walk(n)) - 1
		cells = (n["n"], clock(started_at(r)), status(r, n), exit_text(r), took(r), files_cell(r), f"+{nested}" if nested else "-")
		row = "  ".join(f"{str(v):{align}{size}}" for v, (_, size, align) in zip(cells, COLUMNS, strict=True))
		yield f"{row}  {cut(flat(n['cmd']), width)}"


def file_rows(r, depth, limit):
	counts, snap = changed(r), snapshot(r) or {}
	if counts is None:
		return ["\t" * depth + "files: not recorded"]
	if isinstance(counts, str):
		return ["\t" * depth + f"files: skipped ({counts})"]
	rows = ["\t" * depth + "files: " + ", ".join(f"{counts[k]} {k}" for k in FILE_KINDS)]
	for kind in FILE_KINDS:
		paths = listed(snap, kind)[0]
		shown = paths if limit is None else paths[:limit]
		rows += ["\t" * (depth + 1) + f"{kind}  {p}" for p in shown]
		if counts[kind] > len(shown):
			rows.append("\t" * (depth + 1) + f"... {counts[kind] - len(shown)} more {kind}")
	return rows


def program(cmd):
	return Path(cmd.split(maxsplit=1)[0]).name if cmd.strip() else ""


def nested_rows(root, width):
	"""One row per nested command, indented by depth, folding runs of the same leaf program into one xN row."""
	rows, stack = [], [(root["kids"], 0, 1)]
	while stack:
		kids, i, depth = stack.pop()
		if i >= len(kids):
			continue
		k, run = kids[i], [kids[i]]
		while not k["kids"] and i + len(run) < len(kids):
			nxt = kids[i + len(run)]
			if nxt["kids"] or program(nxt["cmd"]) != program(k["cmd"]) or status(nxt["r"], nxt) != status(k["r"], k):
				break
			run.append(nxt)
		text = k["cmd"] if all(x["cmd"] == k["cmd"] for x in run) else program(k["cmd"])
		fold = f" x{len(run)}" if len(run) > 1 else ""
		link = k["r"].get("parent_link")
		extra = f"  ({link})" if link not in (None, "live", "none") else ""
		lead = "\t" * (depth + 1) + f"#{k['n']}  {status(k['r'], k)}  {took(k['r'])}  "
		rows.append(lead + cut(flat(text), max(width - len(lead) - 8 * depth - len(fold) - len(extra), 20)) + fold + extra)
		stack.append((kids, i + len(run), depth))
		if k["kids"]:
			stack.append((k["kids"], 0, depth + 1))
	return rows


def expanded(nodes, width, base):
	first = True
	for n in nodes:
		if n["setup"]:
			continue
		if not first:
			yield ""
		first = False
		r = n["r"]
		yield headline(n) + f"  cwd {r.get('cwd') or '?'}"
		for part in split(n["cmd"]):
			yield from block(part, 1, width)
		counts = changed(r)
		if isinstance(counts, str) or (counts is not None and any(counts.values())):
			yield from file_rows(r, 1, FILE_ROWS)
		if n["kids"]:
			rows = nested_rows(n, width)
			yield f"\tnested ({sum(1 for _ in walk(n)) - 1})"
			yield from rows[:NESTED_ROWS]
			if len(rows) > NESTED_ROWS:
				yield f"\t\t... {len(rows) - NESTED_ROWS} more rows"
		for name, arrow in (("stdout", "->"), ("stderr", "!>")):
			text, _ = stream(r, name, base)
			if text:
				yield from head_tail(text, 1, OUTPUT_LINES, arrow)


def pairs(value):
	"""Every leaf field of a JSON value as (dotted path, value), depth first, without recursion."""
	stack = [("", value, 0)]
	while stack:
		path, item, depth = stack.pop()
		if depth > MAX_DEPTH and isinstance(item, (dict, list)):
			yield path, f"(nested deeper than {MAX_DEPTH} levels)"
		elif isinstance(item, dict):
			stack.extend(reversed([(f"{path}.{k}" if path else str(k), v, depth + 1) for k, v in item.items()]))
		elif isinstance(item, list) and any(isinstance(v, (dict, list)) for v in item):
			stack.extend(reversed([(f"{path}[{i}]", v, depth + 1) for i, v in enumerate(item)]))
		else:
			yield path, item


def fields(record, depth, width, shown, earlier):
	"""Every field of a record, one per row. A long value printed above in the section is marked, and a
	field the command's earlier line already held with the same value is counted instead of repeated."""
	same = 0
	for path, value in pairs(record):
		if path in earlier and earlier[path] == value:
			same += 1
			continue
		earlier[path] = value
		if isinstance(value, str) and len(value) > 40 and value in shown:
			yield "\t" * depth + f"{path}: (shown above)"
		elif isinstance(value, str) and "\n" in value:
			yield "\t" * depth + f"{path}:"
			yield from block(value, depth + 1, width)
		else:
			text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
			yield from block(f"{path}: {text}", depth, width)
	if same:
		yield "\t" * depth + f"... {same} fields as in the line above"


def process_rows(n, depth=1):
	r, tab = n["r"], "\t" * depth
	ids = [f"{k} {r[k]}" for k in ("pid", "ppid", "pgid", "sid", "start_ticks", "child_pid") if isinstance(r.get(k), (int, str))]
	rows = [tab + "process: " + "  ".join(ids)] if ids else []
	if n.get("inferred"):
		rows.append(tab + f"parent: {n['parent']['id']} (the Codex wrapper that ran it; the trace has no parent links)")
	if n.get("cycle"):
		rows.append(tab + f"parent: {ident(r.get('parent_command_id'))} (the parent links form a cycle, so it is shown at the top level)")
	elif r.get("parent_link") is not None:
		rows.append(tab + f"parent: {ident(r.get('parent_command_id')) or '-'} ({r['parent_link']}), root {ident(r.get('root_command_id')) or '-'}, depth {r.get('depth')}")
	if n["copy"]:
		rows.append(tab + f"command_id: {n['id']} (record {n['copy'] + 1} with this id)")
	ancestry = [a for a in as_list(r.get("ancestry")) if isinstance(a, dict)]
	if ancestry:
		rows.append(tab + "ancestry: " + " <- ".join(f"{a.get('pname')}[{a.get('pid')}]" for a in ancestry))
	if isinstance(r.get("stdio"), list):
		rows.append(tab + "stdio: " + "  ".join(f"{fd}={t}" for fd, t in zip(("0", "1", "2"), r["stdio"], strict=False)))
	if r.get("orphans") is not None:
		orphans = [o for o in as_list(r.get("orphans")) if isinstance(o, dict)]
		rows.append(tab + f"orphans: {len(orphans)}")
		gone = "  (gone 100 ms after the command ended)"
		rows += [
			tab + f"\tpid {o.get('pid')}  {o.get('pname', '')}" + (gone if o.get("still_running") is False else "")
			for o in orphans
		]
	if r.get("end_reason"):
		rows.append(tab + f"end_reason: {r['end_reason']}")
	return rows


def record_sections(n, width, base, depth, shown):
	r, tab = n["r"], "\t" * depth
	yield from process_rows(n, depth)
	t = timing(r)
	if t:
		yield from block("timing: " + "  ".join(f"{k} {v}" for k, v in t.items()), depth, width)
	yield from file_rows(r, depth, None)
	for name in ("stdout", "stderr"):
		text, problem = stream(r, name, base)
		yield tab + f"{name} ({stream_note(r, name)})"
		if problem:
			yield tab + f"\t({problem})"
		elif text:
			yield from block(text, depth + 1, width)
	earlier = {}
	for line_number, record in n["lines"]:
		yield tab + f"line {line_number} ({record.get('event') or 'record'})"
		yield from fields(record, depth + 1, width, shown, earlier)


def verbose(nodes, width, base):
	rule = "=" * min(width, RULE_WIDTH)
	for root in nodes:
		for _, n in walk(root):
			r = n["r"]
			yield rule
			yield headline(n, verbose=True) + ("  " + flat(n["cmd"]) if n["setup"] else "")
			yield f"\tcwd: {r.get('cwd')}"
			yield "\tcommand"
			for part in split(n["cmd"]):
				yield from block(part, 2, width)
			shown = {n["cmd"]}
			yield "\targv"
			argv = r.get("argv")
			for arg in argv if isinstance(argv, list) else [argv]:
				yield from block("" if arg is None else arg, 2, width)
				shown.add(str(arg))
			yield from record_sections(n, width, base, 1, shown)
			for merged in n["merged"]:
				yield f"\texec'd as {merged['id']} (Codex runs the command again in the shell it execs)"
				yield from record_sections(merged, width, base, 2, shown | {str(a) for a in as_list(merged["r"].get("argv"))})
	if nodes:
		yield rule


VIEWS = {"compact": compact, "expanded": expanded, "verbose": verbose}


def recorded_logs(run_dir):
	"""The logs a run's result.jsonl names: its trace_path, then <case>/monitor/<run_token>/commands.jsonl."""
	try:
		rows = (run_dir / "result.jsonl").read_text(encoding="utf-8").splitlines()
		monitor = as_dict(as_dict(json.loads(rows[-1])).get("command_monitor")) if rows else {}
	except (OSError, ValueError, RecursionError):
		return []
	logs = []
	if trace := as_str(monitor.get("trace_path")):
		logs.append(Path(trace))
	if (token := as_str(monitor.get("run_token"))) and Path(token).name == token:
		logs.append(run_dir.parent / "monitor" / token / LOG)
	return logs


def find_log(path):
	"""commands.jsonl itself, the one in a monitor folder or next to a run folder, or the one a run's result names."""
	if path.is_file():
		return path
	for candidate in (path / LOG, path / "monitor" / LOG, path.parent / "monitor" / LOG, *recorded_logs(path)):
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
	parser.add_argument("--width", type=width_arg, default=COMMAND_WIDTH, help=f"characters of command in --compact (default {COMMAND_WIDTH})")
	args = parser.parse_args(argv)
	path = Path(args.path).expanduser()
	log = find_log(path)
	if log is None:
		sys.exit(f"command_view: no {LOG} at {path}")
	mode = args.mode or "compact"
	width = args.width if mode == "compact" else max(shutil.get_terminal_size((120, 24)).columns, 40)
	emit(VIEWS[mode](tree(load(log)), width, log.parent))


if __name__ == "__main__":
	main()
