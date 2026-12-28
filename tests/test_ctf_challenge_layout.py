from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.commands import CommandContext, dispatch
from core.ctf_workspace import init_ctf_metadata, load_ctf_metadata


class CaptureSink:
    def __init__(self):
        self.output: list[str] = []

    def print(self, text: str = "") -> None:
        self.output.append(text)

    def write(self, text: str) -> None:
        self.output.append(text)


LAYOUT = {"README.md", "memory.md", "writeup.md", "ctf.json", "evidence", "scripts"}


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("PAWNLOGIC_HOME", str(tmp_path / "pawn-home"))


def _session(cwd: Path, workspace: Path | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        workspace_dir=str(workspace or (cwd / "session-scratch")),
        cwd=str(cwd),
        messages=[],
        session_id="sid",
    )


def _run(session, arg: str, arg2: str = "") -> CaptureSink:
    sink = CaptureSink()
    asyncio.run(dispatch(CommandContext(
        verb="/ctf",
        arg=arg,
        arg2=arg2,
        session=session,
        sink=sink,
    )))
    return sink


def _names(path: Path) -> set[str]:
    return {item.name for item in path.iterdir()}


def test_metadata_helper_still_writes_ctf_json_in_given_directory(tmp_path):
    init_ctf_metadata(tmp_path, challenge_name="heap warmup")
    assert (tmp_path / "ctf.json").is_file()
    assert load_ctf_metadata(tmp_path).challenge_name == "heap warmup"


def test_init_without_name_uses_next_numbered_directory(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    session = _session(work)
    _run(session, "init")
    challenge = work / "challenge-01"
    assert _names(challenge) == LAYOUT
    assert (challenge / "evidence").is_dir()
    assert (challenge / "scripts").is_dir()
    assert not (work / "ctf.json").exists()
    assert not Path(session.workspace_dir).exists()

    _run(session, "artifact", "evidence/note.txt")
    data = json.loads((challenge / "ctf.json").read_text(encoding="utf-8"))
    assert data["artifacts"] == ["evidence/note.txt"]
    assert not (work / "ctf.json").exists()

    _run(session, "writeup")
    assert (challenge / "writeup.md").is_file()
    assert not (work / "writeup.md").exists()
    assert not (work / "ctf.json").exists()


def test_init_uses_single_attachment_name(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "babyheap.zip").write_bytes(b"PK")
    _run(_session(work), "init")
    assert _names(work / "babyheap") >= LAYOUT
    assert not (work / "challenge-01").exists()


def test_init_fills_existing_challenge_directory_without_overwrite(tmp_path):
    challenge = tmp_path / "kept"
    challenge.mkdir()
    (challenge / "ctf.json").write_text(
        json.dumps({"challenge_name": "kept"}),
        encoding="utf-8",
    )
    (challenge / "README.md").write_text("ORIGINAL README\n", encoding="utf-8")
    (challenge / "memory.md").write_text("ORIGINAL MEMORY\n", encoding="utf-8")
    session = _session(challenge)
    _run(session, "init")
    assert (challenge / "README.md").read_text(encoding="utf-8") == "ORIGINAL README\n"
    assert (challenge / "memory.md").read_text(encoding="utf-8") == "ORIGINAL MEMORY\n"
    assert not (challenge / "challenge-01").exists()
    assert (challenge / "evidence").is_dir()
    assert (challenge / "scripts").is_dir()
    assert (challenge / "writeup.md").is_file()
    assert load_ctf_metadata(challenge).challenge_name == "kept"


def test_rerun_init_from_parent_reuses_initialized_directory(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    session = _session(work)
    _run(session, "init")
    readme = work / "challenge-01" / "README.md"
    readme.write_text("KEEP\n", encoding="utf-8")
    _run(session, "init")
    assert readme.read_text(encoding="utf-8") == "KEEP\n"
    assert not (work / "challenge-02").exists()


def test_later_commands_find_challenge_after_new_session(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _run(_session(work), "init")
    later = _session(work)
    _run(later, "remote", "127.0.0.1:31337")
    data = json.loads((work / "challenge-01" / "ctf.json").read_text(encoding="utf-8"))
    assert data["remote_targets"] == ["127.0.0.1:31337"]
    assert not (work / "ctf.json").exists()


def _dirs(path: Path) -> set[str]:
    return {item.name for item in path.iterdir() if item.is_dir()}


def test_statement_category_and_title_make_type_name(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "challenge.md").write_text(
        "# Baby RSA\n\nCategory: crypto\n", encoding="utf-8"
    )
    _run(_session(work), "init")
    challenge = work / "crypto-Baby-RSA"
    assert _names(challenge) >= LAYOUT
    data = json.loads((challenge / "ctf.json").read_text(encoding="utf-8"))
    assert data["category"] == "crypto"
    assert "- Category: crypto" in (challenge / "README.md").read_text(encoding="utf-8")


def test_chinese_category_line_is_normalized(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "\u9898\u76ee.txt").write_text(
        "\u6807\u9898\uff1alogin\n\u7c7b\u578b\uff1aWeb\n", encoding="utf-8"
    )
    _run(_session(work), "init")
    assert (work / "web-login").is_dir()
    data = json.loads((work / "web-login" / "ctf.json").read_text(encoding="utf-8"))
    assert data["category"] == "web"


def test_attachment_plus_category_flag(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "babyheap.zip").write_bytes(b"PK")
    _run(_session(work), "init", "--category pwn")
    challenge = work / "pwn-babyheap"
    assert _names(challenge) >= LAYOUT
    assert not (work / "babyheap").exists()
    data = json.loads((challenge / "ctf.json").read_text(encoding="utf-8"))
    assert data["category"] == "pwn"


def test_unknown_type_keeps_name_only(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "statement.txt").write_text(
        "Title: Baby RSA\nCategory: blockchain\n", encoding="utf-8"
    )
    _run(_session(work), "init")
    assert (work / "Baby-RSA").is_dir()
    assert not any(name.startswith("blockchain-") for name in _dirs(work))


def test_attachment_extension_does_not_imply_type(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "capture.pcap").write_bytes(b"\xd4\xc3\xb2\xa1")
    _run(_session(work), "init")
    assert (work / "capture").is_dir()
    assert not (work / "forensics-capture").exists()


def test_type_known_but_name_unknown_is_numbered(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "pwn-01").mkdir()
    (work / "pwn-01" / "notes.txt").write_text("taken", encoding="utf-8")
    _run(_session(work), "init", "-c reverse")
    # pwn-01 is unrelated; reverse numbering starts at 01.
    assert _names(work / "reverse-01") >= LAYOUT
    assert not (work / "challenge-01").exists()


def test_type_numbering_skips_used_names(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    # A directory, so it is not mistaken for a single attachment file.
    (work / "misc-01").mkdir()
    (work / "misc-01" / "taken.txt").write_text("taken", encoding="utf-8")
    _run(_session(work), "init", "--category misc")
    assert (work / "misc-02").is_dir()
    assert (work / "misc-01" / "taken.txt").read_text(encoding="utf-8") == "taken"


def test_no_double_prefix(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "pwn_babyheap.zip").write_bytes(b"PK")
    _run(_session(work), "init", "--category pwn")
    assert (work / "pwn_babyheap").is_dir()
    assert not (work / "pwn-pwn_babyheap").exists()

    other = tmp_path / "other"
    other.mkdir()
    (other / "task.md").write_text("Title: Web-login\nCategory: web\n", encoding="utf-8")
    _run(_session(other), "init")
    assert (other / "Web-login").is_dir()
    assert not (other / "web-Web-login").exists()


def test_explicit_name_still_gets_type_prefix(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _run(_session(work), "init", "login --category web")
    assert (work / "web-login").is_dir()
    assert not (work / "login").exists()


def test_rerun_does_not_rename_or_duplicate_typed_directory(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "babyheap.zip").write_bytes(b"PK")
    session = _session(work)
    _run(session, "init", "--category pwn")
    readme = work / "pwn-babyheap" / "README.md"
    readme.write_text("KEEP\n", encoding="utf-8")
    _run(session, "init")
    _run(_session(work), "init", "--category pwn")
    assert readme.read_text(encoding="utf-8") == "KEEP\n"
    assert _dirs(work) == {"pwn-babyheap"}

    _run(_session(work), "writeup")
    assert (work / "pwn-babyheap" / "writeup.md").is_file()
    assert not (work / "writeup.md").exists()
    assert not (work / "ctf.json").exists()


def test_existing_challenge_directory_is_not_renamed(tmp_path):
    challenge = tmp_path / "kept"
    challenge.mkdir()
    (challenge / "ctf.json").write_text(
        json.dumps({"challenge_name": "kept"}), encoding="utf-8"
    )
    (challenge / "challenge.txt").write_text(
        "Title: Other\nCategory: pwn\n", encoding="utf-8"
    )
    _run(_session(challenge), "init")
    assert challenge.is_dir()
    assert not (tmp_path / "pwn-kept").exists()
    assert not (challenge / "pwn-Other").exists()
    data = json.loads((challenge / "ctf.json").read_text(encoding="utf-8"))
    assert data["challenge_name"] == "kept"
    assert data["category"] == "pwn"


def test_inferred_category_does_not_overwrite_existing(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "challenge.md").write_text("Title: Baby RSA\nCategory: crypto\n", encoding="utf-8")
    _run(_session(work), "init")
    meta = work / "crypto-Baby-RSA" / "ctf.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["category"] = "manual"
    meta.write_text(json.dumps(data), encoding="utf-8")
    _run(_session(work), "init")
    assert json.loads(meta.read_text(encoding="utf-8"))["category"] == "manual"
    assert _dirs(work) == {"crypto-Baby-RSA"}
