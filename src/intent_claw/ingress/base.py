"""Backward-compat re-export. BaseIngress is no longer the base class;
channels use BaseChannel, connectors use BaseConnector directly."""

from __future__ import annotations

from intent_claw.channels.base import BaseChannel as BaseIngress
from intent_claw.models.ingress import SourceConfig

__all__ = ["BaseIngress", "SourceConfig"]

IngressConfig = SourceConfig
