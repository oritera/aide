from __future__ import annotations

from mtp.core.docgen import (
    register_namespace,
    register_toolset,
    register_tool,
    register_namespace_tool,
)
from mtp.infra import registry


def test_register_namespace() -> None:
    """Test registering a namespace without decorators."""
    register_namespace("test_ns", None)
    
    assert "test_ns" in registry.list_namespaces()
    ns = registry.get_namespace("test_ns")
    assert ns is not None
    assert ns.name == "test_ns"


def test_register_toolset() -> None:
    """Test registering a toolset without decorators."""
    register_namespace("test_ns2", None)
    register_toolset("test_ns2", "test_toolset", None)
    
    toolsets = registry.list_toolsets("test_ns2")
    assert "test_toolset" in toolsets
    ts = registry.get_toolset("test_ns2", "test_toolset")
    assert ts is not None
    assert ts.name == "test_toolset"


def test_register_tool() -> None:
    """Test registering a tool without decorators."""
    def sample_tool(x: int) -> int:
        """A sample tool."""
        return x * 2
    
    register_namespace("test_ns3", None)
    register_toolset("test_ns3", "test_toolset", None)
    register_tool("test_ns3", "test_toolset", "sample_tool", sample_tool)
    
    tools = registry.list_tools("test_ns3", "test_toolset")
    assert "sample_tool" in tools
    tool = registry.get_tool("test_ns3", "test_toolset", "sample_tool")
    assert tool is not None
    assert tool.name == "sample_tool"


def test_register_namespace_tool() -> None:
    """Test registering a namespace-level tool without decorators."""
    def ns_tool(x: int) -> int:
        """A namespace-level tool."""
        return x + 1
    
    register_namespace("test_ns4", None)
    register_namespace_tool("test_ns4", "ns_tool", ns_tool)
    
    ns = registry.get_namespace("test_ns4")
    assert ns is not None
    assert "ns_tool" in ns.tools
    tool = ns.tools["ns_tool"]
    assert tool.name == "ns_tool"
