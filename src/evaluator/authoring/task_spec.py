"""Writes the small task.toml used by cupola task init."""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Any

from constants import TASK_MANIFEST_FILENAME
from models import TaskManifest


def write_task_spec(task: TaskManifest, task_dir: Path) -> Path:
	task_dir.mkdir(parents=True, exist_ok=True)
	path = task_dir / TASK_MANIFEST_FILENAME
	path.write_text(task_spec_to_toml(task), encoding="utf-8")
	return path


def task_spec_to_toml(task: TaskManifest) -> str:
	lines: list[str] = [f"id = {_toml_value(task.id)}", ""]
	instructions_payload = task.run.instructions.model_dump(mode="json", exclude_none=True)
	if not task.run.instructions.required_evidence:
		instructions_payload.pop("required_evidence")
	sections: list[tuple[str, dict[str, Any]]] = [
		("goal", task.goal.model_dump(mode="json", exclude_none=True)),
		("run", {"id": task.run.id}),
		("run.instructions", instructions_payload),
		("run.runtime", task.run.runtime.model_dump(mode="json", exclude_none=True)),
		(
			"run.artifact_requirements",
			task.run.artifact_requirements.model_dump(mode="json", exclude_none=True),
		),
		("run.prompt", task.run.prompt.model_dump(mode="json", exclude_none=True)),
		*(
			[("run.prepare", task.run.prepare.model_dump(mode="json"))]
			if task.run.prepare.remove
			else []
		),
		("oracle", task.oracle.model_dump(mode="json", exclude_none=True)),
		("upstream", task.upstream.model_dump(mode="json", exclude_none=True)),
		("paper", task.paper.model_dump(mode="json", exclude_none=True)),
	]

	for name, payload in sections:
		lines.append(f"[{name}]")
		for key, value in payload.items():
			if key == "hardware" and isinstance(value, dict):
				continue
			lines.append(f"{key} = {_toml_value(value)}")
		lines.append("")

		hardware = payload.get("hardware")
		if isinstance(hardware, dict):
			lines.append(f"[{name}.hardware]")
			for key, value in hardware.items():
				lines.append(f"{key} = {_toml_value(value)}")
			lines.append("")

	return "\n".join(lines).rstrip() + "\n"


def _toml_value(value: Any) -> str:
	if isinstance(value, Enum):
		return json.dumps(value.value)
	if isinstance(value, str):
		return json.dumps(value)
	if isinstance(value, bool):
		return "true" if value else "false"
	if isinstance(value, int | float):
		return str(value)
	if isinstance(value, list | tuple):
		return "[" + ", ".join(_toml_value(item) for item in value) + "]"
	if isinstance(value, dict):
		items = (
			f"{json.dumps(str(key))} = {_toml_value(item)}"
			for key, item in value.items()
			if item is not None
		)
		return "{" + ", ".join(items) + "}"
	if value is None:
		return '""'
	raise TypeError(f"unsupported TOML value: {value!r}")
