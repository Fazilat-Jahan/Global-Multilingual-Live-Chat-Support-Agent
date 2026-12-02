"""Chunk 21.1 (spec 4.2): `python -m backend.scripts.create_admin`. The
password comes only from the prompt (never argv), must match twice and meet
the 10-character policy; the stored value is an argon2id hash."""

import pytest

from backend.scripts import create_admin as cli


def _prompt(*answers: str):
    replies = iter(answers)
    return lambda _label: next(replies)


@pytest.fixture
def created(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []

    async def fake_run(email: str, name: str, password_hash: str) -> bool:
        calls.append((email, name, password_hash))
        return True

    monkeypatch.setattr(cli, "_run", fake_run)
    return calls


def test_creates_admin_with_argon2id_hash(created, capsys: pytest.CaptureFixture[str]):
    code = cli.main(["--email", "Owner@Example.com", "--name", "Owner"], prompt=_prompt("s3cure-pass!", "s3cure-pass!"))
    assert code == 0
    email, name, password_hash = created[0]
    assert email.lower() == "owner@example.com" and name == "Owner"
    assert password_hash.startswith("$argon2id$") and "s3cure" not in password_hash
    out = capsys.readouterr()
    assert "s3cure" not in out.out + out.err


def test_password_is_never_a_command_line_argument(created):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--email", "a@example.com", "--password", "s3cure-pass!"], prompt=_prompt())
    assert exc.value.code == 2
    assert not created


def test_mismatched_passwords_are_refused(created, capsys: pytest.CaptureFixture[str]):
    assert cli.main(["--email", "a@example.com"], prompt=_prompt("s3cure-pass!", "s3cure-pass?")) == 1
    assert "do not match" in capsys.readouterr().err
    assert not created


def test_short_password_is_refused(created, capsys: pytest.CaptureFixture[str]):
    assert cli.main(["--email", "a@example.com"], prompt=_prompt("short", "short")) == 1
    assert "at least 10" in capsys.readouterr().err
    assert not created


def test_invalid_email_is_refused_before_prompting(created):
    def no_prompt(_label: str) -> str:
        raise AssertionError("must not prompt for an invalid email")

    assert cli.main(["--email", "not-an-email"], prompt=no_prompt) == 1
    assert not created


def test_existing_email_exits_1(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    async def exists(*_args: str) -> bool:
        return False

    monkeypatch.setattr(cli, "_run", exists)
    assert cli.main(["--email", "a@example.com"], prompt=_prompt("s3cure-pass!", "s3cure-pass!")) == 1
    assert "already exists" in capsys.readouterr().err


def test_database_unreachable_exits_2_without_details(monkeypatch: pytest.MonkeyPatch, capsys):
    async def down(*_args: str) -> bool:
        raise OSError("connection refused to postgres://user:secret@host")

    monkeypatch.setattr(cli, "_run", down)
    assert cli.main(["--email", "a@example.com"], prompt=_prompt("s3cure-pass!", "s3cure-pass!")) == 2
    err = capsys.readouterr().err
    assert "could not reach the database" in err and "secret" not in err
