"""Shared dynamic value aliases for intent_core."""

from __future__ import annotations

from typing import TypeAlias

from pydantic import BaseModel, ConfigDict, Field, field_validator

JsonScalar: TypeAlias = str | int | float | bool | None
JsonArray: TypeAlias = list[object]
JsonObject: TypeAlias = dict[str, object]
JsonValue: TypeAlias = JsonScalar | JsonArray | JsonObject

MetadataMap: TypeAlias = dict[str, object]
RuntimeValue: TypeAlias = object
RuntimeMap: TypeAlias = dict[str, RuntimeValue]
NodeOutputMap: TypeAlias = dict[str, RuntimeValue]
RuntimeOutputs: TypeAlias = dict[str, NodeOutputMap]
TypeHintValue: TypeAlias = object
TypeHintMap: TypeAlias = dict[str, TypeHintValue]

ToolArguments: TypeAlias = dict[str, object]
RawToolArguments: TypeAlias = str | ToolArguments
TokenUsage: TypeAlias = dict[str, int]
UsageMetric: TypeAlias = int | float
UsageMetrics: TypeAlias = dict[str, UsageMetric]
ModelTypeMap: TypeAlias = dict[str, type[BaseModel]]
GraphModelDefinition: TypeAlias = JsonObject | type[BaseModel]
GraphModels: TypeAlias = dict[str, GraphModelDefinition]

ToolsetToolFilter: TypeAlias = bool | list[str]
NamespaceToolFilter: TypeAlias = bool | dict[str, ToolsetToolFilter]
ToolFilter: TypeAlias = dict[str, NamespaceToolFilter]

OutputSchema: TypeAlias = type[BaseModel] | type[str]


class ToolPolicy(BaseModel):
    """Explicit tool visibility policy for one activation/execution scope."""

    model_config = ConfigDict(extra="forbid")

    hidden_builtins: set[str] = Field(default_factory=set)
    hidden_tools: ToolFilter = Field(default_factory=dict)

    @field_validator("hidden_builtins", mode="before")
    @classmethod
    def _normalize_hidden_builtins(cls, value: object) -> set[str]:
        if value is None:
            return set()
        if isinstance(value, str):
            return {value} if value.strip() else set()
        if isinstance(value, (set, list, tuple)):
            return {str(item) for item in value if str(item).strip()}
        raise ValueError(f"hidden_builtins must be str, list, or set; got {type(value).__name__}")

    def merge(self, other: "ToolPolicy | None") -> "ToolPolicy":
        if other is None:
            return self.model_copy(deep=True)
        return ToolPolicy(
            hidden_builtins=set(self.hidden_builtins) | set(other.hidden_builtins),
            hidden_tools=merge_tool_filters(self.hidden_tools, other.hidden_tools),
        )


def _merge_toolset_filter(
    left: ToolsetToolFilter | None,
    right: ToolsetToolFilter,
) -> ToolsetToolFilter:
    if left is True or right is True:
        return True
    if left is None:
        return list(right)
    return list(dict.fromkeys([*left, *right]))


def _merge_namespace_filter(
    left: NamespaceToolFilter | None,
    right: NamespaceToolFilter,
) -> NamespaceToolFilter:
    if left is True or right is True:
        return True
    if left is None:
        return dict(right)
    merged: dict[str, ToolsetToolFilter] = dict(left)
    for toolset, rule in right.items():
        merged[toolset] = _merge_toolset_filter(merged.get(toolset), rule)
    return merged


def merge_tool_filters(left: ToolFilter, right: ToolFilter) -> ToolFilter:
    merged: ToolFilter = dict(left)
    for namespace, rule in right.items():
        merged[namespace] = _merge_namespace_filter(merged.get(namespace), rule)
    return merged
