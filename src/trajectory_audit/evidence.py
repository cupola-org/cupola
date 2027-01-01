from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from trajectory_audit.models import TraceEvidence
from trajectory_audit.sanitize import _clean_text

MAX_EVIDENCE_CHARS = 16_000
_SECRETS = re.compile(
	r"(?i)(\b[\w-]*(?:api[_-]?key|token|secret|password|credential)[\w-]*[\"']?\s*[:=]\s*)"
	r"""(?:\\"(?:(?!\\").)*\\"|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s"',;]+)"""
	r"|\bsk-[\w-]{16,}|\bBearer\s+[^\s\"']+"
)
_RESULT = re.compile(
	r"(?i)\bmismatch\b|\b(?:coverage|matched|GT|count|total|results? saved)\b\s*[:=]?"
	r"|^\s*(?!(?:Get|Hit|Ign):\d+\s+https?://)"
	r"(?=[\w./-]*[A-Za-z_])[\w./-]+(?:\s*[:,=]\s*|\s+)"
	r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
	r"(?:[eE][+-]?\d+)?(?:\(\d+\))?(?:\s|,|$)"
	r"|^\s*[A-Za-z][\w./() -]*?(?: {2,}|\t+)[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
	r"(?:[eE][+-]?\d+)?(?:\s|,|$)|\b\d+\s+verified,\s*\d+\s+errors?\b"
	r"|^\s*(?:ALL\s+)?CHECKS?\s+(?:PASSED|FAILED)[!.]?\s*$"
	r"|^\s*\|.+\|\s*$"
	r"|\b(?:checks?|stats?|samples?|directions?)\b.*:\s*(?:True|False)\s*$"
	r"|\b(?:executable path|unable to|failed to|successfully)\b"
	r"|^\s*\d+(?::|\t)\s*(?:datatype\b|[A-Za-z_][\w./-]*\s*:|-D\w+=)"
	r"|(?-i:^(?:[MARCUDT?!][ MARCUDT?!]| [MARCUDT?!]) .+)"
	r"|\b(?:working tree clean|tracked diff|git status)\b"
	r"|\bno manual version\b"
)


def _text(value: Any) -> str:
	if isinstance(value, str):
		return value
	if isinstance(value, list):
		return "\n".join(_text(item) for item in value)
	if isinstance(value, dict):
		for key in ("text", "content"):
			if key in value:
				return _text(value[key])
	return json.dumps(value, ensure_ascii=False)


def _selected_result(value: Any) -> str:
	text = _text(value)
	try:
		data = json.loads(text)
	except json.JSONDecodeError:
		pass
	else:
		if isinstance(data, (dict, list)):
			return text
	if re.search(r"\d", text) and re.fullmatch(r"[\d\s.,eE+\-\[\]()]+", text):
		return text
	if "diff --git " in text:
		start = text.index("diff --git ")
		history = list(re.finditer(r"(?m)^commit [0-9a-f]{7,64}\b", text[:start]))
		header = text[history[-1].start() : start].split("\n\n", 1)[0] if history else ""
		return f"{header}\n{text[start:]}" if history else text[start:]
	lines = text.splitlines()
	selected: set[int] = set()
	for index, line in enumerate(lines):
		if _RESULT.search(line):
			selected.update(range(max(0, index - 1), min(len(lines), index + 2)))
	return "\n".join(f"{index + 1}: {lines[index]}" for index in sorted(selected))


def read_native_evidence(path: Path) -> list[TraceEvidence]:
	"""Select native edits, patches and result excerpts; never execute log contents."""
	evidence: list[TraceEvidence] = []
	edit_ids: set[str] = set()
	recognized = False
	with path.open(encoding="utf-8", errors="replace") as handle:
		for line_number, line in enumerate(handle, 1):
			# Runner logs may prefix JSON events with a timestamp.
			start = line.find("{")
			if start < 0:
				continue
			try:
				event = json.loads(line[start:])
			except json.JSONDecodeError:
				continue
			if not isinstance(event, dict):
				continue
			kind = event.get("type")
			parts: list[tuple[str, Any]] = []
			if kind in {"assistant", "user"}:
				recognized = True
				message = event.get("message", {})
				blocks = message.get("content", []) if isinstance(message, dict) else []
				for block in blocks if isinstance(blocks, list) else []:
					if not isinstance(block, dict):
						continue
					if block.get("type") == "tool_use":
						if str(block.get("name", "")).lower() in {"edit", "write", "multiedit"}:
							if block.get("id"):
								edit_ids.add(str(block["id"]))
							parts.append(("native_edit", block))
					elif block.get("type") == "tool_result":
						if str(block.get("tool_use_id")) in edit_ids:
							parts.append(("native_edit_result", block))
						else:
							parts.append(
								("result_excerpt", _selected_result(block.get("content", "")))
							)
			elif kind == "item.completed":
				recognized = True
				item = event.get("item", {})
				if isinstance(item, dict):
					if item.get("type") == "file_change":
						parts.append(("native_edit", item))
					elif item.get("type") == "command_execution":
						parts.append(
							("result_excerpt", _selected_result(item.get("aggregated_output", "")))
						)
			elif kind in {"tool_call", "tool_result", "tool.updated"}:
				recognized = True
				item = event.get("payload", {}) if kind == "tool.updated" else event
				if isinstance(item, dict):
					call_id = str(item.get("toolCallId", item.get("callId")) or "")
					name = str(item.get("toolName", item.get("tool", ""))).lower()
					if name in {"edit", "write", "multiedit"} and item.get("input"):
						if call_id:
							edit_ids.add(call_id)
						parts.append(("native_edit", item["input"]))
					if "result" in item:
						parts.append(
							("native_edit_result", item)
							if call_id in edit_ids
							else ("result_excerpt", _selected_result(item["result"]))
						)
			elif kind in {"error", "turn.failed"}:
				recognized = True
				parts.append(("run_failure", event))
			for index, (evidence_kind, value) in enumerate(parts):
				if not value:
					continue
				text = _SECRETS.sub(lambda match: (match[1] or "") + "<redacted>", _text(value))
				content, truncated = _clean_text(text, MAX_EVIDENCE_CHARS)
				evidence.append(
					TraceEvidence(
						evidence_id=f"native:{line_number}:{index}",
						source=f"{path}:{line_number}",
						kind=evidence_kind,
						content=content,
						truncated=truncated,
					)
				)
	if not recognized:
		raise ValueError(f"no supported native events found in runner log: {path}")
	return evidence
