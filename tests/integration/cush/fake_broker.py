"""A fake command broker that drives the real cush binary.

The shell monitor is under test, so these tests do not talk to broker.py. A failure here must point
at the
shell monitor, never at the real broker. This is the smallest server that speaks the shell
monitor's protocol
correctly. It records every message it receives and lets a test choose the verdict.

Wire format, as implemented in src/runtime/monitors/cush/bin/src/main.rs::

	u32 payload_length (big endian) | u8 frame_kind | payload

One shell invocation is one connection::

	cush -> command_info
		 <- decision
	cush -> started                (once the child is running)
	cush -> stdout / stderr        (once, after the child has exited)
	cush -> end
"""

from __future__ import annotations

import json
import socket
import struct
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import IO, Any

COMMAND_INFO = 0
STDOUT = 1
STDERR = 2
END = 3
DECISION = 4
STARTED = 5

FRAME_NAMES = {
	COMMAND_INFO: "command_info",
	STDOUT: "stdout",
	STDERR: "stderr",
	END: "end",
	STARTED: "started",
	DECISION: "decision",
}

_HEADER = struct.Struct(">IB")

#: How long a test waits for the shell monitor to finish before giving up.
DEFAULT_TIMEOUT = 30.0


class BrokerError(RuntimeError):
	"""Raised when the shell monitor sends something the protocol does not allow."""


def encode_frame(kind: int, payload: bytes) -> bytes:
	"""Returns one wire message carrying payload."""
	return _HEADER.pack(len(payload), kind) + payload


def _read_exactly(reader: IO[bytes], size: int) -> bytes | None:
	"""Reads exactly size bytes, or returns None at a clean end of stream."""
	data = bytearray()
	while len(data) < size:
		chunk = reader.read(size - len(data))
		if not chunk:
			if not data:
				return None
			raise BrokerError("connection ended mid-frame")
		data.extend(chunk)
	return bytes(data)


def read_frame(reader: IO[bytes]) -> tuple[int, bytes] | None:
	"""Reads one message, or returns None once the shell monitor has closed the connection."""
	header = _read_exactly(reader, _HEADER.size)
	if header is None:
		return None
	length, kind = _HEADER.unpack(header)
	if kind not in FRAME_NAMES:
		raise BrokerError(f"unknown frame kind {kind}")
	payload = b"" if length == 0 else _read_exactly(reader, length)
	if payload is None:
		raise BrokerError("connection ended mid-frame")
	return kind, payload


@dataclass
class Decision:
	"""The verdict this broker returns for every command it is asked about."""

	allow: bool = True
	reason: str = ""
	exit_code: int = 126
	command_id: str = "cmd-0001"
	subreaper: bool = False

	def payload(self) -> bytes:
		"""Returns the JSON body of the decision message."""
		return json.dumps(
			{
				"command_id": self.command_id,
				"allow": self.allow,
				"reason": self.reason,
				"exit_code": self.exit_code,
				"subreaper": self.subreaper,
			}
		).encode("utf-8")


@dataclass
class Session:
	"""Everything one shell monitor connection sent, in the order it arrived."""

	frames: list[tuple[int, bytes]] = field(default_factory=list)
	error: str | None = None
	finished: threading.Event = field(default_factory=threading.Event)

	@property
	def kinds(self) -> list[int]:
		"""Returns the message kinds received, in order."""
		return [kind for kind, _ in self.frames]

	@property
	def kind_names(self) -> list[str]:
		"""Returns the names of the message kinds received, in order."""
		return [FRAME_NAMES[kind] for kind in self.kinds]

	def payloads(self, kind: int) -> list[bytes]:
		"""Returns every body received for one message kind."""
		return [payload for received, payload in self.frames if received == kind]

	@property
	def command_info(self) -> dict[str, Any]:
		"""Returns the decoded command_info body."""
		payloads = self.payloads(COMMAND_INFO)
		if not payloads:
			raise BrokerError("no command_info frame was received")
		decoded: dict[str, Any] = json.loads(payloads[0])
		return decoded

	@property
	def stdout(self) -> bytes:
		"""Returns the captured stdout, joined across messages."""
		return b"".join(self.payloads(STDOUT))

	@property
	def stderr(self) -> bytes:
		"""Returns the captured stderr, joined across messages."""
		return b"".join(self.payloads(STDERR))

	@property
	def started(self) -> dict[str, Any] | None:
		"""Returns the decoded started body, or None if it never arrived."""
		payloads = self.payloads(STARTED)
		if not payloads:
			return None
		decoded: dict[str, Any] = json.loads(payloads[0])
		return decoded

	@property
	def end(self) -> dict[str, Any] | None:
		"""Returns the decoded end body, or None if it never arrived."""
		payloads = self.payloads(END)
		if not payloads:
			return None
		decoded: dict[str, Any] = json.loads(payloads[0])
		return decoded


class FakeBroker:
	"""A broker that listens on a unix socket and records what the shell monitor says.

	It is started before a test gets it, so the socket already exists and no readiness sleep is
	needed. Each connection is served on its own thread, the way a real broker serves nested shells.
	"""

	def __init__(self, socket_path: Path, decision: Decision | None = None) -> None:
		"""Prepares a broker that will listen on socket_path."""
		self.socket_path = socket_path
		self.decision = decision or Decision()
		self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
		self._sessions: list[Session] = []
		self._condition = threading.Condition()
		self._workers: list[threading.Thread] = []
		self._accept_thread: threading.Thread | None = None
		self._stopping = False

	def start(self) -> "FakeBroker":
		"""Binds, listens and starts accepting. Returns once the socket exists."""
		self.socket_path.parent.mkdir(parents=True, exist_ok=True)
		self._server.bind(str(self.socket_path))
		self._server.listen(16)
		self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
		self._accept_thread.start()
		return self

	def stop(self) -> None:
		"""Stops accepting and waits for the connections already in flight."""
		self._stopping = True
		self._server.close()
		if self._accept_thread is not None:
			self._accept_thread.join(timeout=5.0)
		for worker in list(self._workers):
			worker.join(timeout=5.0)
		self.socket_path.unlink(missing_ok=True)

	@property
	def sessions(self) -> list[Session]:
		"""Returns the sessions seen so far, in connection order."""
		with self._condition:
			return list(self._sessions)

	def wait_for_session(self, index: int = 0, timeout: float = DEFAULT_TIMEOUT) -> Session:
		"""Waits for connection index to arrive and finish, then returns it."""
		deadline = timeout
		with self._condition:
			while len(self._sessions) <= index:
				if not self._condition.wait(timeout=deadline):
					raise AssertionError(
						f"cush opened {len(self._sessions)} connection(s); "
						f"expected at least {index + 1}"
					)
			session = self._sessions[index]
		if not session.finished.wait(timeout=timeout):
			raise AssertionError(
				f"connection {index} never finished; frames so far: {session.kind_names}"
			)
		return session

	def _accept_loop(self) -> None:
		while not self._stopping:
			try:
				connection, _ = self._server.accept()
			except OSError:
				return
			worker = threading.Thread(target=self._serve, args=(connection,), daemon=True)
			self._workers.append(worker)
			worker.start()

	def _serve(self, connection: socket.socket) -> None:
		session = Session()
		with self._condition:
			self._sessions.append(session)
			self._condition.notify_all()
		try:
			with connection, connection.makefile("rb") as reader:
				while True:
					frame = read_frame(reader)
					if frame is None:
						return
					session.frames.append(frame)
					if frame[0] == COMMAND_INFO:
						connection.sendall(encode_frame(DECISION, self.decision.payload()))
		except Exception as exc:
			session.error = f"{type(exc).__name__}: {exc}"
		finally:
			session.finished.set()

	def __enter__(self) -> "FakeBroker":
		"""Enters a context that stops the broker on exit."""
		return self

	def __exit__(
		self,
		exc_type: type[BaseException] | None,
		exc: BaseException | None,
		traceback: TracebackType | None,
	) -> None:
		"""Stops the broker."""
		self.stop()


__all__ = [
	"COMMAND_INFO",
	"DECISION",
	"END",
	"FRAME_NAMES",
	"STARTED",
	"STDERR",
	"STDOUT",
	"BrokerError",
	"Decision",
	"FakeBroker",
	"Session",
	"encode_frame",
	"read_frame",
]
