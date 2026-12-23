"""Runs subprocesses and captures their output for oracle checks."""

from __future__ import annotations

import codecs
import dataclasses
import locale
import pathlib
import selectors
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import IO, cast

from constants import SUBPROCESS_WAIT_TIMEOUT

DEFAULT_MAX_CAPTURE_CHARS = 16_384
_TRUNCATION_SUFFIX = "\n... [output truncated]"


@dataclasses.dataclass(frozen=True, slots=True)
class ProcResult:
	"""Captured result of an oracle subprocess.

	Attributes:
		returncode: Exit code, or None if the process timed out.
		stdout: Captured standard output.
		stderr: Captured standard error.
		timed_out: Whether the process ran past its timeout.
	"""

	returncode: int | None
	stdout: str
	stderr: str
	timed_out: bool


def decode_text(value: bytes | str | None) -> str:
	"""Converts optional subprocess output to text.

	Invalid UTF-8 bytes are replaced so the output stays readable.
	"""
	if value is None:
		return ""
	if isinstance(value, bytes):
		return value.decode("utf-8", errors="replace")
	return value


def truncate_text(text: str, max_chars: int) -> str:
	"""Limits captured text and marks output that was truncated."""
	if len(text) <= max_chars:
		return text
	return text[:max_chars] + _TRUNCATION_SUFFIX


def _notify_output(
	*,
	stdout: str,
	stderr: str,
	on_chunk: Callable[[str, str], None] | None,
) -> None:
	"""Forwards captured output to an optional observer."""
	if on_chunk is None:
		return
	if stdout:
		on_chunk("stdout", stdout)
	if stderr:
		on_chunk("stderr", stderr)


def proc_result_from_completed_process(
	result: subprocess.CompletedProcess[str],
	*,
	capture_limit_chars: int,
	on_chunk: Callable[[str, str], None] | None,
) -> ProcResult:
	"""Converts a finished subprocess result to the oracle result format.

	Args:
		result: Finished subprocess result.
		capture_limit_chars: Most characters kept per output stream.
		on_chunk: Optional callback that gets the full output.

	Returns:
		The converted process result.
	"""
	stdout = result.stdout or ""
	stderr = result.stderr or ""

	_notify_output(
		stdout=stdout,
		stderr=stderr,
		on_chunk=on_chunk,
	)

	return ProcResult(
		returncode=result.returncode,
		stdout=truncate_text(stdout, capture_limit_chars),
		stderr=truncate_text(stderr, capture_limit_chars),
		timed_out=False,
	)


def proc_result_from_timeout(
	exc: subprocess.TimeoutExpired,
	*,
	capture_limit_chars: int,
	on_chunk: Callable[[str, str], None] | None,
) -> ProcResult:
	"""Converts a subprocess timeout to the oracle result format.

	Args:
		exc: Timeout exception, holding any output captured before the timeout.
		capture_limit_chars: Most characters kept per output stream.
		on_chunk: Optional callback that gets the full output.

	Returns:
		The result of a timed-out process.
	"""
	stdout = decode_text(exc.stdout)
	stderr = decode_text(exc.stderr)

	_notify_output(
		stdout=stdout,
		stderr=stderr,
		on_chunk=on_chunk,
	)

	return ProcResult(
		returncode=None,
		stdout=truncate_text(stdout, capture_limit_chars),
		stderr=truncate_text(stderr, capture_limit_chars),
		timed_out=True,
	)


def stream_subprocess(
	proc: subprocess.Popen[bytes],
	*,
	timeout_seconds: float,
	on_chunk: Callable[[str, bytes], None],
	drain_after_kill: bool = False,
) -> tuple[int | None, bool]:
	"""Streams stdout and stderr until the process exits or times out.

	A selector reads both streams, so neither pipe can block the other. On timeout the process is
	killed, and its remaining output may be read for a short time.

	Args:
		proc: Process with binary stdout and stderr pipes.
		timeout_seconds: Time limit.
		on_chunk: Callback that gets a stream name and the raw output bytes.
		drain_after_kill: Whether to read the remaining output after the kill.

	Returns:
		The exit code and whether the process timed out. The exit code is None on timeout.
	"""
	stdout = proc.stdout
	stderr = proc.stderr
	assert stdout is not None
	assert stderr is not None

	selector = selectors.DefaultSelector()
	try:
		selector.register(stdout, selectors.EVENT_READ, data="stdout")
		selector.register(stderr, selectors.EVENT_READ, data="stderr")
		deadline = time.monotonic() + timeout_seconds
		timed_out = False

		def close_stream(stream: IO[bytes]) -> None:
			"""Unregisters and closes a stream, ignoring errors."""
			try:
				selector.unregister(stream)
			except Exception:
				pass
			try:
				stream.close()
			except Exception:
				pass

		while selector.get_map():
			remaining = deadline - time.monotonic()
			if remaining <= 0:
				timed_out = True
				break

			# Poll in short intervals so the timeout is noticed quickly.
			for key, _mask in selector.select(timeout=min(0.25, remaining)):
				stream = cast(IO[bytes], key.fileobj)
				chunk = stream.read(8192)
				if not chunk:
					close_stream(stream)
					continue
				on_chunk(cast(str, key.data), chunk)

		if timed_out:
			try:
				proc.kill()
			except Exception:
				pass

			# Some processes print useful output while they are being killed.
			if drain_after_kill:
				drain_deadline = time.monotonic() + 1.0
				while selector.get_map() and time.monotonic() < drain_deadline:
					for key, _mask in selector.select(timeout=0.1):
						stream = cast(IO[bytes], key.fileobj)
						chunk = stream.read(8192)
						if not chunk:
							close_stream(stream)
							continue
						on_chunk(cast(str, key.data), chunk)

			# Collect the killed process's exit status. Keep the output even if it does not exit in
			# time.
			try:
				proc.wait(timeout=SUBPROCESS_WAIT_TIMEOUT)
			except Exception:
				pass
			return None, True

		try:
			return proc.wait(timeout=SUBPROCESS_WAIT_TIMEOUT), False
		except Exception:
			# On some platforms the exit status may already have been collected.
			return proc.returncode, False
	finally:
		selector.close()


def _write_stdin(stream: IO[bytes] | None, data: bytes) -> None:
	"""Writes data to a process's standard input and closes it, even if the process exits first."""
	assert stream is not None
	try:
		with stream:
			stream.write(data)
	except OSError:
		pass


def run_subprocess_capture(
	*,
	cmd: str | Sequence[str],
	cwd: pathlib.Path | None,
	env: Mapping[str, str] | None,
	timeout_seconds: float,
	use_shell: bool = False,
	capture_limit_chars: int = DEFAULT_MAX_CAPTURE_CHARS,
	drain_after_kill: bool = False,
	encoding: str | None = None,
	on_chunk: Callable[[str, str], None] | None = None,
	stdin_text: str | None = None,
) -> ProcResult:
	"""Runs a subprocess, streaming its output and keeping a limited copy.

	Output is decoded as it arrives, so a multibyte character split across two reads comes out
	whole. Callbacks get all decoded output. The returned result keeps at most capture_limit_chars
	characters of each stream.

	Args:
		cmd: Shell command or argument list.
		cwd: Working directory.
		env: Full environment of the process.
		timeout_seconds: Time limit.
		use_shell: Whether to run the command through the system shell.
		capture_limit_chars: Most characters kept per stream.
		drain_after_kill: Whether to read the remaining output after a timeout.
		encoding: Output encoding, by default the system's preferred one.
		on_chunk: Optional callback that gets decoded output as it arrives.
		stdin_text: Text written to the standard input, which is empty when this is None.

	Returns:
		The captured process result.

	Raises:
		ValueError: If capture_limit_chars is not positive.
		OSError: If the process cannot start.
	"""
	if capture_limit_chars <= 0:
		raise ValueError("capture_limit_chars must be > 0")

	proc = subprocess.Popen(
		cmd,
		cwd=cwd,
		env=dict(env) if env is not None else None,
		stdin=subprocess.DEVNULL if stdin_text is None else subprocess.PIPE,
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		shell=use_shell,
		text=False,
	)

	# Each stream has its own decoder, which holds its partial characters.
	codec_name = encoding or locale.getpreferredencoding(False) or "utf-8"
	if stdin_text is not None:
		# A thread writes the input, so a process that prints before it reads cannot block on it.
		data = stdin_text.encode(codec_name)
		threading.Thread(target=_write_stdin, args=(proc.stdin, data), daemon=True).start()
	stdout_decoder = codecs.getincrementaldecoder(codec_name)(errors="replace")
	stderr_decoder = codecs.getincrementaldecoder(codec_name)(errors="replace")

	stdout_parts: list[str] = []
	stderr_parts: list[str] = []
	stdout_len = 0
	stderr_len = 0
	stdout_overflow = False
	stderr_overflow = False

	def append_bounded(
		parts: list[str],
		current_len: int,
		text: str,
	) -> tuple[int, bool]:
		"""Appends text without exceeding the configured capture limit."""
		if current_len >= capture_limit_chars:
			return current_len, True

		remaining = capture_limit_chars - current_len
		if len(text) <= remaining:
			parts.append(text)
			return current_len + len(text), False

		parts.append(text[:remaining])
		return capture_limit_chars, True

	def handle_text(stream_name: str, text: str) -> None:
		"""Forwards decoded output and keeps a limited copy."""
		nonlocal stdout_len, stderr_len
		nonlocal stdout_overflow, stderr_overflow

		if not text:
			return

		if on_chunk is not None:
			on_chunk(stream_name, text)

		if stream_name == "stdout":
			stdout_len, overflowed = append_bounded(
				stdout_parts,
				stdout_len,
				text,
			)
			stdout_overflow = stdout_overflow or overflowed
		else:
			stderr_len, overflowed = append_bounded(
				stderr_parts,
				stderr_len,
				text,
			)
			stderr_overflow = stderr_overflow or overflowed

	def handle_raw(stream_name: str, raw: bytes) -> None:
		"""Decodes a raw stream chunk using the corresponding decoder."""
		decoder = stdout_decoder if stream_name == "stdout" else stderr_decoder
		handle_text(stream_name, decoder.decode(raw))

	returncode, timed_out = stream_subprocess(
		proc,
		timeout_seconds=float(timeout_seconds),
		on_chunk=handle_raw,
		drain_after_kill=drain_after_kill,
	)

	# Flush any partial characters left in the decoders after both streams close.
	handle_text("stdout", stdout_decoder.decode(b"", final=True))
	handle_text("stderr", stderr_decoder.decode(b"", final=True))

	stdout = "".join(stdout_parts)
	stderr = "".join(stderr_parts)
	if stdout_overflow:
		stdout += _TRUNCATION_SUFFIX
	if stderr_overflow:
		stderr += _TRUNCATION_SUFFIX

	return ProcResult(
		returncode=returncode,
		stdout=stdout,
		stderr=stderr,
		timed_out=timed_out,
	)
