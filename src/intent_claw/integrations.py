"""Dynamic integration config resolution for aide."""

from collections.abc import Mapping
from copy import deepcopy
import os
from typing import cast

from intent_config import ConfigManager
from intent_config.manager import set_dotted_value
from intent_core.models.types import JsonObject


def _copy_json_object(value: object) -> JsonObject:
    if isinstance(value, dict):
        return deepcopy(cast(JsonObject, value))
    return {}


def get_integration_config(
    name: str,
    *,
    required: bool = False,
    env_overrides: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
) -> JsonObject:
    config = ConfigManager().config.claw.integrations.get(name, {})
    resolved = _copy_json_object(config)
    env_source = os.environ if env is None else env

    for env_key, config_key in (env_overrides or {}).items():
        value = env_source.get(env_key)
        if value in (None, ""):
            continue
        set_dotted_value(cast(dict[str, object], resolved), config_key, value)

    if required and not resolved:
        raise ValueError(f"{name} integration is not configured")

    return resolved
