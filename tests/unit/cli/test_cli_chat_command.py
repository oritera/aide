"""Unit tests for CLI chat session normalization."""

from aide.cli.cmd.chat import _normalize_cli_session, _resume_metadata


class TestNormalizeCliSession:
    def test_default_session(self):
        assert _normalize_cli_session(None) == ("cli", None)

    def test_prefixed_session(self):
        assert _normalize_cli_session("cli:thread-1") == ("thread-1", "cli:thread-1")

    def test_unprefixed_session(self):
        assert _normalize_cli_session("thread-1") == ("thread-1", "cli:thread-1")


def test_resume_metadata_preserves_jsonl_path() -> None:
    assert _resume_metadata(jsonl="prior.jsonl") == {
        "sender_id": "user",
        "resume_from_jsonl": "prior.jsonl",
    }
