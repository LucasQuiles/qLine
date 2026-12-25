"""The Bash records name the memory notes a shell command names or lists: names only, also past the preview cut."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1]
BODY = "body that must never be logged"


def _load(monkeypatch, filename):
    monkeypatch.syspath_prepend(str(HOOKS))
    spec = importlib.util.spec_from_file_location(filename[:-3].replace("-", "_") + "_under_test", HOOKS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The secret registry has its own tests; here the stored text stays as it is.
    monkeypatch.setattr(module, "scrub_secrets", lambda text: text)
    return module


@pytest.fixture()
def obs(monkeypatch):
    monkeypatch.syspath_prepend(str(HOOKS))
    import obs_utils
    return obs_utils


@pytest.fixture()
def project(tmp_path):
    proj = tmp_path / "projects" / "demo-project"
    (proj / "memory").mkdir(parents=True)
    for name in ("alpha-rule.md", "beta-fact.md", "MEMORY.md"):
        (proj / "memory" / name).write_text(BODY + "\n")
    (proj / "memory" / "notes.txt").write_text("not a note\n")
    return proj


@pytest.fixture()
def record(monkeypatch, tmp_path, project):
    """Run the Bash hook on one call; return the record it appends."""
    hook = _load(monkeypatch, "obs-posttool-bash.py")
    records = []
    monkeypatch.setattr(hook, "append_event", lambda *a, **k: None)
    monkeypatch.setattr(hook, "update_health", lambda *a, **k: None)
    monkeypatch.setattr(hook, "_atomic_jsonl_append", lambda path, rec: records.append(rec) or True)

    def run(command, stdout="", transcript=project / "s.jsonl"):
        data = {"tool_name": "Bash", "tool_use_id": "t1", "tool_input": {"command": command},
                "tool_response": {"stdout": stdout, "stderr": ""}}
        if transcript is not None:
            data["transcript_path"] = str(transcript)
        hook._handle(data, "sess-1", str(tmp_path / "pkg"))
        assert len(records) == 1
        return records[0]

    return run


def _fields(rec):
    return rec["memory_notes_cmd"], rec["memory_notes_out"], rec["memory_notes_known"]


def test_a_note_named_past_the_preview_cut_is_recorded(record):
    rec = record("cd memory; echo " + "x" * 600 + "; cat alpha-rule.md")
    assert "alpha-rule.md" not in rec["command_preview"]  # the control: the preview alone loses it
    assert _fields(rec) == (["alpha-rule.md"], [], 3)


def test_notes_a_search_printed_are_recorded_apart(record):
    rec = record("grep -l rule *.md", "beta-fact.md\nalpha-rule.md\n")
    assert _fields(rec) == ([], ["beta-fact.md", "alpha-rule.md"], 3)


def test_only_the_name_of_a_real_note_counts(record):
    rec = record("cat README.md /any/where/memory/alpha-rule.md notes.txt gamma.md ./beta-fact.md")
    assert rec["memory_notes_cmd"] == ["alpha-rule.md", "beta-fact.md"]


def test_no_text_of_a_note_is_stored(record):
    assert BODY not in json.dumps(record("cat alpha-rule.md"))


@pytest.mark.parametrize("transcript", [None, "/nonexistent/projects/p/s.jsonl", "/no/project/above/s.jsonl"])
def test_an_unknown_memory_folder_gives_empty_lists_and_zero_known(record, transcript):
    assert _fields(record("cat alpha-rule.md", "alpha-rule.md\n", transcript)) == ([], [], 0)


def test_each_name_once_and_at_most_the_cap(record, project, obs):
    for i in range(60):
        (project / "memory" / f"n{i:02d}.md").write_text("x\n")
    rec = record("cat " + " ".join(f"n{i:02d}.md" for i in range(60)) + " n00.md alpha-rule.md")
    assert rec["memory_notes_cmd"] == [f"n{i:02d}.md" for i in range(obs._MAX_NOTE_NAMES)]


def test_a_helper_transcript_below_the_project_finds_the_same_memory_folder(record, project):
    rec = record("cat alpha-rule.md", transcript=project / "sess-1" / "subagents" / "agent-a.jsonl")
    assert _fields(rec) == (["alpha-rule.md"], [], 3)


def test_a_name_at_the_end_of_a_sentence_counts_and_a_longer_file_name_does_not(record):
    rec = record("echo ok", "See beta-fact.md. Then (alpha-rule.md), not alpha-rule.md.bak")
    assert rec["memory_notes_out"] == ["beta-fact.md", "alpha-rule.md"]


def test_text_that_cannot_name_a_note_does_not_read_the_folder(record, obs, monkeypatch):
    def no_listing(path):
        raise AssertionError("the memory folder was listed")

    monkeypatch.setattr(obs.os, "listdir", no_listing)
    assert _fields(record("ls -la", "total 0\n")) == ([], [], None)


@pytest.mark.parametrize("text", [None, 7, ["alpha-rule.md"], ""])
def test_text_that_is_no_string_names_nothing(obs, project, text):
    fields = obs.memory_notes({"transcript_path": str(project / "s.jsonl")}, text, text)
    assert fields == {"memory_notes_cmd": [], "memory_notes_out": [], "memory_notes_known": None}


@pytest.mark.parametrize("transcript, folder", [
    ("/a/projects/p/s.jsonl", "/a/projects/p"),
    ("/a/projects/p/sess/subagents/agent.jsonl", "/a/projects/p"),
    ("/a/projects/p/projects/inner/s.jsonl", "/a/projects/p/projects/inner"),
    ("/a/b/s.jsonl", None),
    ("", None),
])
def test_project_folder(obs, transcript, folder):
    assert obs.project_folder(transcript) == folder


@pytest.fixture()
def failed(monkeypatch, tmp_path, project):
    """Run the failure hook on one failed call; return the data of the event it appends."""
    hook = _load(monkeypatch, "obs-posttool-failure.py")
    events = []
    monkeypatch.setattr(hook, "append_event", lambda root, name, session, data, **k: events.append(data))

    def run(tool_name, tool_input, error):
        hook._handle({"tool_name": tool_name, "tool_use_id": "t2", "tool_input": tool_input, "error": error,
                      "transcript_path": str(project / "s.jsonl")}, "sess-1", str(tmp_path / "pkg"))
        assert len(events) == 1
        return events[0]

    return run


def test_a_failed_command_gets_the_same_fields(failed):
    data = failed("Bash", {"command": "cat alpha-rule.md missing.md"}, "cat: missing.md: No such file\nbeta-fact.md\n")
    assert _fields(data) == (["alpha-rule.md"], ["beta-fact.md"], 3)


def test_a_failed_tool_that_is_no_shell_command_gets_no_note_fields(failed):
    assert "memory_notes_cmd" not in failed("Read", {"file_path": "/x/memory/alpha-rule.md"}, "alpha-rule.md")
