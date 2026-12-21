from __future__ import annotations

import argparse
from collections.abc import Iterator

import pytest

from cli import _build_parser


def _commands(
	parser: argparse.ArgumentParser, name: str = "cupola"
) -> Iterator[tuple[str, argparse.ArgumentParser]]:
	yield name, parser
	for action in parser._actions:
		if isinstance(action, argparse._SubParsersAction):
			for child_name, child in action.choices.items():
				yield from _commands(child, f"{name} {child_name}")


COMMANDS = dict(_commands(_build_parser()))


@pytest.mark.parametrize("name", COMMANDS)
def test_every_argument_has_help(name: str) -> None:
	parser = COMMANDS[name]
	missing = [
		action.dest
		for action in parser._actions
		if not isinstance(action, argparse._SubParsersAction) and not action.help
	]

	assert parser.description, f"{name} has no description"
	assert missing == []


@pytest.mark.parametrize("name", COMMANDS)
def test_every_subcommand_has_a_help_line(name: str) -> None:
	for action in COMMANDS[name]._actions:
		if isinstance(action, argparse._SubParsersAction):
			listed = {choice.dest for choice in action._choices_actions if choice.help}
			assert set(action.choices) <= listed
