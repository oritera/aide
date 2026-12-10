"""Dynamic discovery of BaseConnector subclasses from workspace/connectors/*.py."""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import logging
import sys
from pathlib import Path

from intent_claw.connector.base import BaseConnector
from intent_claw.models.connector import ConnectorInfo

log = logging.getLogger(__name__)


class ConnectorLoader:
    def __init__(self, workspace: Path) -> None:
        self.connectors_dir = workspace / "connectors"
        self.connectors: dict[str, BaseConnector] = {}

    def discover(self) -> None:
        """Import workspace/connectors/*.py and instantiate BaseConnector subclasses."""
        self.connectors.clear()
        if not self.connectors_dir.exists():
            return
        for f in sorted(self.connectors_dir.iterdir()):
            if not f.suffix == ".py":
                continue
            if f.name.startswith("_"):
                continue
            try:
                self._load_module(f)
            except Exception as exc:
                log.warning("Failed to load connector %s: %s", f.name, exc)

    def _load_module(self, path: Path) -> None:
        digest = hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:10]
        module_name = f"_connector_{path.stem}_{digest}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            return
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise

        for attr_name in dir(module):
            obj = getattr(module, attr_name)
            if (
                inspect.isclass(obj)
                and issubclass(obj, BaseConnector)
                and obj is not BaseConnector
                and not inspect.isabstract(obj)
            ):
                try:
                    instance = obj()
                    name = instance.config.name
                    self.connectors[name] = instance
                    log.info("Discovered connector: %s", name)
                except Exception as exc:
                    log.warning("Failed to instantiate %s: %s", attr_name, exc)

    def get(self, name: str) -> BaseConnector | None:
        return self.connectors.get(name)

    def items(self) -> dict[str, BaseConnector]:
        return self.connectors

    def list_connectors(self) -> list[ConnectorInfo]:
        return [
            ConnectorInfo.from_config(c.config)
            for c in self.connectors.values()
        ]
