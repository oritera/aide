"""Tests for ConnectorLoader — dynamic discovery from workspace/connectors/*.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from intent_claw.connector.loader import ConnectorLoader


VALID_CONNECTOR = '''
from intent_claw.connector import BaseConnector, ConnectorConfig, ConnectorEvent

class MyConnector(BaseConnector):
    config = ConnectorConfig(
        name="my_conn",
        description="Test connector",
        mode="parallel",
        concurrency=2,
    )

    async def fetch(self):
        return [ConnectorEvent(content="hello", key="1")]
'''

ANOTHER_CONNECTOR = '''
from intent_claw.connector import BaseConnector, ConnectorConfig, ConnectorEvent

class AnotherConnector(BaseConnector):
    config = ConnectorConfig(
        name="another",
        description="Another connector",
        enabled=False,
    )

    async def fetch(self):
        return []
'''

INVALID_CONNECTOR = '''
this is not valid python %%%
'''

PRIVATE_MODULE = '''
# This should be skipped
from intent_claw.connector import BaseConnector, ConnectorConfig, ConnectorEvent

class PrivateConnector(BaseConnector):
    config = ConnectorConfig(name="private")
    async def fetch(self):
        return []
'''


class TestConnectorLoader:
    def test_discover_empty(self, tmp_path: Path) -> None:
        loader = ConnectorLoader(tmp_path)
        loader.discover()
        assert loader.connectors == {}

    def test_discover_no_directory(self, tmp_path: Path) -> None:
        # connectors dir doesn't exist at all
        loader = ConnectorLoader(tmp_path)
        loader.discover()
        assert len(loader.connectors) == 0
        assert loader.list_connectors() == []

    def test_discover_valid_connector(self, tmp_path: Path) -> None:
        connectors_dir = tmp_path / "connectors"
        connectors_dir.mkdir()
        (connectors_dir / "my_conn.py").write_text(VALID_CONNECTOR, encoding="utf-8")

        loader = ConnectorLoader(tmp_path)
        loader.discover()

        assert "my_conn" in loader.connectors
        conn = loader.get("my_conn")
        assert conn is not None
        assert conn.config.name == "my_conn"
        assert conn.config.description == "Test connector"
        assert conn.config.mode == "parallel"
        assert conn.config.concurrency == 2

    def test_discover_skip_invalid(self, tmp_path: Path) -> None:
        connectors_dir = tmp_path / "connectors"
        connectors_dir.mkdir()
        (connectors_dir / "bad.py").write_text(INVALID_CONNECTOR, encoding="utf-8")

        loader = ConnectorLoader(tmp_path)
        loader.discover()  # Should not raise

        assert len(loader.connectors) == 0

    def test_discover_skip_underscore(self, tmp_path: Path) -> None:
        connectors_dir = tmp_path / "connectors"
        connectors_dir.mkdir()
        (connectors_dir / "_private.py").write_text(PRIVATE_MODULE, encoding="utf-8")

        loader = ConnectorLoader(tmp_path)
        loader.discover()

        assert len(loader.connectors) == 0

    def test_discover_multiple(self, tmp_path: Path) -> None:
        connectors_dir = tmp_path / "connectors"
        connectors_dir.mkdir()
        (connectors_dir / "my_conn.py").write_text(VALID_CONNECTOR, encoding="utf-8")
        (connectors_dir / "another.py").write_text(ANOTHER_CONNECTOR, encoding="utf-8")

        loader = ConnectorLoader(tmp_path)
        loader.discover()

        assert len(loader.connectors) == 2
        assert "my_conn" in loader.connectors
        assert "another" in loader.connectors

    def test_list_connectors(self, tmp_path: Path) -> None:
        connectors_dir = tmp_path / "connectors"
        connectors_dir.mkdir()
        (connectors_dir / "my_conn.py").write_text(VALID_CONNECTOR, encoding="utf-8")

        loader = ConnectorLoader(tmp_path)
        loader.discover()

        listing = loader.list_connectors()
        assert len(listing) == 1
        assert listing[0].name == "my_conn"
        assert listing[0].description == "Test connector"
        assert listing[0].mode == "parallel"
        assert listing[0].enabled is True

    def test_get_nonexistent(self, tmp_path: Path) -> None:
        loader = ConnectorLoader(tmp_path)
        loader.discover()
        assert loader.get("nonexistent") is None

    def test_rediscover_clears_old(self, tmp_path: Path) -> None:
        connectors_dir = tmp_path / "connectors"
        connectors_dir.mkdir()
        (connectors_dir / "my_conn.py").write_text(VALID_CONNECTOR, encoding="utf-8")

        loader = ConnectorLoader(tmp_path)
        loader.discover()
        assert len(loader.connectors) == 1

        # Remove the file and re-discover
        (connectors_dir / "my_conn.py").unlink()
        loader.discover()
        assert len(loader.connectors) == 0
