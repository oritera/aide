"""Tests for multi-workspace isolation."""

import asyncio
import threading

import pytest

from mtp.runtime import Instance, set_instance, reset_instance, get_instance, heap_set, heap_get


def test_namespace_isolation():
    """WS-A variables are not visible in WS-B."""
    a = Instance(heap={})
    b = Instance(heap={})
    a.exec_sync(code="secret = 42")
    out = b.exec_sync(code="result = 'secret' in dir()")
    assert out.result is False
    out = a.exec_sync(code="result = secret")
    assert out.result == 42


def test_heap_isolation():
    """Each Instance has an independent heap."""
    a = Instance(heap={})
    b = Instance(heap={})
    a.exec_sync(code="heap['x'] = 1")
    b.exec_sync(code="heap['x'] = 2")
    assert a.heap["x"] == 1
    assert b.heap["x"] == 2


def test_heap_function_routing():
    """Module-level heap_get/set route to the current Instance."""
    a = Instance(heap={})
    token = set_instance(a)
    try:
        heap_set("k", "v")
        assert heap_get("k") == "v"
        assert a.heap["k"] == "v"
    finally:
        reset_instance(token)


def test_builtins_isolation():
    """Instance A builtins don't leak to Instance B."""
    a = Instance(heap={}, builtins={"my_tool": lambda: "a"})
    b = Instance(heap={})
    out_a = a.exec_sync(code="result = my_tool()")
    assert out_a.result == "a"
    out_b = b.exec_sync(code="result = 'my_tool' in dir()")
    assert out_b.result is False


def test_set_reset_instance_token():
    """set_instance returns token, reset_instance restores previous."""
    a, b = Instance(heap={}), Instance(heap={})
    t1 = set_instance(a)
    t2 = set_instance(b)
    assert get_instance() is b
    reset_instance(t2)
    assert get_instance() is a
    reset_instance(t1)


def test_concurrent_isolation():
    """Two workspaces executing concurrently don't interfere."""
    results = {}

    async def ws_task(name, inst):
        token = set_instance(inst)
        try:
            inst.exec_sync(code=f"ws = '{name}'")
            await asyncio.sleep(0.01)
            out = inst.exec_sync(code="result = ws")
            results[name] = out.result
        finally:
            reset_instance(token)

    async def main():
        a, b = Instance(heap={}), Instance(heap={})
        await asyncio.gather(ws_task("A", a), ws_task("B", b))

    asyncio.run(main())
    assert results["A"] == "A" and results["B"] == "B"


def test_registry_filter():
    """Registry.filter() returns a filtered subset."""
    from mtp.infra.registry import Registry

    r = Registry()
    r.register_namespace("ns1", None)
    r.register_namespace("ns2", None)
    r.register_toolset("ns1", "ts1", None)
    r.register_tool("ns1", "ts1", "tool_a", lambda: None)
    r.register_tool("ns1", "ts1", "tool_b", lambda: None)
    r.register_namespace_tool("ns2", "tool_c", lambda: None)

    filtered = r.filter(namespaces=["ns1"])
    assert "ns1" in filtered.list_namespaces()
    assert "ns2" not in filtered.list_namespaces()


def test_registry_filter_toolsets():
    """Registry.filter() with toolset-level filtering."""
    from mtp.infra.registry import Registry

    r = Registry()
    r.register_toolset("ns1", "ts1", None)
    r.register_toolset("ns1", "ts2", None)
    r.register_tool("ns1", "ts1", "tool_a", lambda: None)
    r.register_tool("ns1", "ts2", "tool_b", lambda: None)

    filtered = r.filter(toolsets=["ns1.ts1"])
    ns = filtered.get_namespace("ns1")
    assert ns is not None
    assert "ts1" in ns.toolsets
    assert "ts2" not in ns.toolsets


def test_registry_filter_tools():
    """Registry.filter() with tool-level filtering."""
    from mtp.infra.registry import Registry

    r = Registry()
    r.register_toolset("ns1", "ts1", None)
    r.register_tool("ns1", "ts1", "tool_a", lambda: None)
    r.register_tool("ns1", "ts1", "tool_b", lambda: None)

    filtered = r.filter(tools=["ns1.ts1.tool_a"])
    ts = filtered.get_toolset("ns1", "ts1")
    assert ts is not None
    assert "tool_a" in ts.tools
    assert "tool_b" not in ts.tools


def test_registry_filter_none_returns_all():
    """Registry.filter() with all None args returns everything."""
    from mtp.infra.registry import Registry

    r = Registry()
    r.register_toolset("ns1", "ts1", None)
    r.register_tool("ns1", "ts1", "tool_a", lambda: None)

    filtered = r.filter()
    assert filtered.list_namespaces() == r.list_namespaces()


def test_heap_isolation_via_exec():
    """heap_get/heap_set inside exec() route to the Instance's heap."""
    a = Instance(heap={})
    b = Instance(heap={})
    a.exec_sync(code="from mtp.runtime import heap_set; heap_set('x', 100)")
    b.exec_sync(code="from mtp.runtime import heap_get; result = heap_get('x')")
    assert b.exec_sync(code="result = heap_get('x')").result is None
    assert a.heap.get("x") == 100


def test_locks_isolation():
    """Each Instance has its own lock pool."""
    a = Instance(heap={})
    b = Instance(heap={})
    token_a = set_instance(a)
    from mtp.runtime import heap_lock, heap_release
    heap_lock("mykey")
    reset_instance(token_a)

    # b should be able to lock the same key independently
    token_b = set_instance(b)
    acquired = False
    from mtp.runtime import heap_try_lock
    acquired = heap_try_lock("mykey")
    assert acquired is True
    heap_release("mykey")
    reset_instance(token_b)

    # Clean up a's lock
    token_a2 = set_instance(a)
    heap_release("mykey")
    reset_instance(token_a2)
