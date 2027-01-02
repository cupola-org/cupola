"""Sets PYTHONPATH so subprocess oracle runners can import src/."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent.parent / "src"
_SRC_STR = str(_SRC)

_FAKEBIN = Path(__file__).resolve().parent / ".fakebin"
_FAKEBIN.mkdir(exist_ok=True)
_FAKE_TOOLS = {
	"rustc": "rustc 1.83.0\n",
	"cargo": "cargo 1.83.0\n",
	"node": "v20.0.0\n",
	"make": "GNU Make 4.4\n",
}
for name, output in _FAKE_TOOLS.items():
	path = _FAKEBIN / name
	if not path.exists():
		path.write_text(
			f"#!/usr/bin/env sh\nprintf '%s' '{output}'\n",
			encoding="utf-8",
		)
		path.chmod(0o755)


@pytest.fixture(autouse=True)
def _integration_env(monkeypatch: pytest.MonkeyPatch) -> None:
	"""Puts src/ on PYTHONPATH and the stubs first on PATH, for integration tests only.

	Setting them when this module was imported changed the environment of every test in the session,
	so a unit test that runs the real node got the stub.
	"""
	entries = [e for e in os.environ.get("PYTHONPATH", "").split(os.pathsep) if e]
	if _SRC_STR not in entries:
		entries.insert(0, _SRC_STR)
	monkeypatch.setenv("PYTHONPATH", os.pathsep.join(entries))

	path_entries = [str(_FAKEBIN)]
	existing_path = os.environ.get("PATH", "")
	if existing_path:
		path_entries.append(existing_path)
	monkeypatch.setenv("PATH", os.pathsep.join(path_entries))
