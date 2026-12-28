from __future__ import annotations

from cli import _build_parser, _run_options

_RUN = ["task", "run", "--agent", "claude", "--model", "m"]


def test_oracle_fail_fast_defaults_off() -> None:
	args = _build_parser().parse_args([*_RUN, "some_task"])

	assert _run_options(args).oracle_fail_fast is False


def test_oracle_fail_fast_flag_sets_run_option() -> None:
	args = _build_parser().parse_args([*_RUN, "--oracle-fail-fast", "some_task"])

	assert _run_options(args).oracle_fail_fast is True


def test_task_oracle_accepts_oracle_fail_fast() -> None:
	args = _build_parser().parse_args(["task", "oracle", "--oracle-fail-fast", "some_task"])

	assert args.oracle_fail_fast is True
