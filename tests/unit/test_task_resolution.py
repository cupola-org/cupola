from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli import cli_main
from constants import DEFAULT_EXPECTED_OUTPUT_PATH
from evaluator.registry import TaskResolutionError, resolve_task_ref
from project_config import ProjectState, load_project_config


def _make_task(path: Path) -> Path:
	path.mkdir(parents=True)
	(path / "task.toml").write_text('id = "x"\n', encoding="utf-8")
	return path.resolve()


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
	"""Builds a workspace and makes its root the current directory."""
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	root = tmp_path / "ws"
	root.mkdir()
	(root / "cupola.toml").write_text("", encoding="utf-8")
	(root / "tasks.json").write_text(
		json.dumps(
			{
				"tasks_dir": "aebench",
				"tasks": {
					"listed": {"path": "aebench/listed"},
					"moved": {"path": "elsewhere/moved"},
				},
			}
		),
		encoding="utf-8",
	)
	_make_task(root / "aebench" / "listed")
	_make_task(root / "aebench" / "unlisted")
	_make_task(root / "elsewhere" / "moved")
	_make_task(root / "drafts" / "loose")
	monkeypatch.chdir(root)
	return root.resolve()


def _state(root: Path) -> ProjectState:
	return load_project_config(root)


@pytest.mark.parametrize(
	"ref",
	["aebench/listed", "./aebench/listed", "listed"],
)
def test_relative_paths_and_registered_ids_resolve_to_the_task(workspace: Path, ref: str) -> None:
	assert (
		resolve_task_ref(ref, project_state=_state(workspace)) == workspace / "aebench" / "listed"
	)


def test_absolute_path_resolves_to_itself(workspace: Path) -> None:
	ref = str(workspace / "aebench" / "listed")

	assert (
		resolve_task_ref(ref, project_state=_state(workspace)) == workspace / "aebench" / "listed"
	)


def test_registered_id_uses_the_tasks_json_path(workspace: Path) -> None:
	assert (
		resolve_task_ref("moved", project_state=_state(workspace))
		== workspace / "elsewhere" / "moved"
	)


def test_unregistered_task_resolves_by_path(workspace: Path) -> None:
	state = _state(workspace)

	assert resolve_task_ref("drafts/loose", project_state=state) == workspace / "drafts" / "loose"
	assert resolve_task_ref("aebench/unlisted", project_state=state) == (
		workspace / "aebench" / "unlisted"
	)


def test_unregistered_id_in_the_tasks_dir_resolves(workspace: Path) -> None:
	assert (
		resolve_task_ref("unlisted", project_state=_state(workspace))
		== workspace / "aebench" / "unlisted"
	)


def test_paths_relative_to_the_root_resolve_from_a_subdirectory(
	workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.chdir(workspace / "drafts")
	state = load_project_config(Path.cwd())

	assert resolve_task_ref("loose", project_state=state) == workspace / "drafts" / "loose"
	assert (
		resolve_task_ref("aebench/listed", project_state=state) == workspace / "aebench" / "listed"
	)


@pytest.mark.parametrize("ref", ["nope", "aebench/nope", "aebench/aebench/listed"])
def test_unknown_ref_raises_a_clear_error(workspace: Path, ref: str) -> None:
	with pytest.raises(TaskResolutionError, match=f"cannot resolve task reference: {ref}"):
		resolve_task_ref(ref, project_state=_state(workspace))


def test_registered_id_with_a_missing_dir_names_the_registered_path(workspace: Path) -> None:
	(workspace / "elsewhere" / "moved" / "task.toml").unlink()

	with pytest.raises(TaskResolutionError, match="elsewhere/moved"):
		resolve_task_ref("moved", project_state=_state(workspace))


def test_registered_id_with_a_missing_dir_does_not_fall_back_to_a_local_dir(
	workspace: Path,
) -> None:
	(workspace / "elsewhere" / "moved" / "task.toml").unlink()
	_make_task(workspace / "moved")

	with pytest.raises(TaskResolutionError, match="elsewhere/moved"):
		resolve_task_ref("moved", project_state=_state(workspace))


def test_registered_id_that_is_also_a_local_task_dir_stops(
	workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_make_task(workspace / "drafts" / "listed")
	monkeypatch.chdir(workspace / "drafts")

	with pytest.raises(TaskResolutionError, match="ambiguous task reference: listed") as error:
		resolve_task_ref("listed", project_state=load_project_config(Path.cwd()))

	assert "aebench/listed" in str(error.value)
	assert str(workspace / "drafts" / "listed") in str(error.value)


def test_registered_id_that_is_also_a_task_dir_at_the_root_stops(workspace: Path) -> None:
	_make_task(workspace / "listed")

	with pytest.raises(TaskResolutionError, match="ambiguous task reference: listed"):
		resolve_task_ref("listed", project_state=_state(workspace))


def test_ambiguous_id_written_as_a_path_resolves_to_that_path(
	workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	_make_task(workspace / "drafts" / "listed")
	monkeypatch.chdir(workspace / "drafts")
	state = load_project_config(Path.cwd())

	assert resolve_task_ref("./listed", project_state=state) == workspace / "drafts" / "listed"
	assert (
		resolve_task_ref("aebench/listed", project_state=state) == workspace / "aebench" / "listed"
	)


def test_registered_id_from_its_own_parent_dir_is_not_ambiguous(
	workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.chdir(workspace / "aebench")
	state = load_project_config(Path.cwd())

	assert resolve_task_ref("listed", project_state=state) == workspace / "aebench" / "listed"


def test_task_template_writes_into_the_referenced_task(workspace: Path) -> None:
	assert cli_main(["task", "template", "aebench/unlisted"]) == 0

	assert (workspace / "aebench" / "unlisted" / "oracles").is_dir()
	assert not (workspace / "aebench" / "aebench").exists()


def test_task_init_and_template_expect_the_same_output(workspace: Path) -> None:
	assert cli_main(["task", "init", "--blank", "--id", "fresh"]) == 0
	assert cli_main(["task", "template", "aebench/unlisted"]) == 0

	expected = f"EXPECTED_OUTPUT_PATH = {DEFAULT_EXPECTED_OUTPUT_PATH!r}\n"
	for task in ("fresh", "unlisted"):
		constants = workspace / "aebench" / task / "oracles" / "task_constants.py"
		assert expected in constants.read_text(encoding="utf-8")


def test_task_command_reports_an_unknown_ref(
	workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	assert cli_main(["task", "validate", "aebench/nope"]) == 2

	assert "cannot resolve task reference: aebench/nope" in capsys.readouterr().err
	assert not (workspace / "aebench" / "aebench").exists()


def test_task_init_places_a_new_task_in_the_tasks_dir_or_target_dir(workspace: Path) -> None:
	assert cli_main(["task", "init", "--blank", "--id", "fresh"]) == 0
	assert cli_main(["task", "init", "--blank", "--id", "other", "--target-dir", "drafts/new"]) == 0

	assert (workspace / "aebench" / "fresh" / "task.toml").is_file()
	assert (workspace / "drafts" / "new" / "task.toml").is_file()


def test_task_init_prints_the_new_task_dir(
	workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	assert cli_main(["task", "init", "--blank", "--id", "fresh"]) == 0

	assert f"Initialized task: {workspace / 'aebench' / 'fresh'}\n" in capsys.readouterr().out
