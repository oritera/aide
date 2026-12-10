from __future__ import annotations

from types import SimpleNamespace

import pytest

from intent_config import IOAConfig
from intent_claw.ioa import autostart


def test_local_ioa_endpoint_accepts_loopback_http_urls() -> None:
    endpoint = autostart.local_ioa_endpoint("http://localhost:19100/")

    assert endpoint is not None
    assert endpoint.base_url == "http://127.0.0.1:19100"
    assert endpoint.host == "127.0.0.1"
    assert endpoint.port == 19100


@pytest.mark.parametrize(
    "base_url",
    [
        "",
        "http://127.0.0.1",
        "https://127.0.0.1:19100",
        "http://192.168.1.10:19100",
        "http://0.0.0.0:19100",
    ],
)
def test_local_ioa_endpoint_rejects_remote_or_unsupported_urls(base_url: str) -> None:
    assert autostart.local_ioa_endpoint(base_url) is None


@pytest.mark.asyncio
async def test_ensure_local_ioa_running_skips_remote_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_available(*args, **kwargs):
        raise AssertionError("remote URLs must not be probed")

    monkeypatch.setattr(autostart, "is_ioa_available", fail_available)

    result = await autostart.ensure_local_ioa_running(
        IOAConfig(base_url="http://ioa.example:19100")
    )

    assert result is None


@pytest.mark.asyncio
async def test_ensure_local_ioa_running_does_not_spawn_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def available(base_url: str, *, timeout: float = 1.0) -> bool:
        assert base_url == "http://127.0.0.1:19100"
        return True

    def fail_resolve(command: str) -> str | None:
        raise AssertionError("available IOA should not spawn another process")

    monkeypatch.setattr(autostart, "is_ioa_available", available)
    monkeypatch.setattr(autostart, "_resolve_command", fail_resolve)

    result = await autostart.ensure_local_ioa_running(
        IOAConfig(base_url="http://127.0.0.1:19100")
    )

    assert result is None


@pytest.mark.asyncio
async def test_ensure_local_ioa_running_warns_when_command_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def unavailable(base_url: str, *, timeout: float = 1.0) -> bool:
        return False

    monkeypatch.setattr(autostart, "is_ioa_available", unavailable)
    monkeypatch.setattr(autostart, "_resolve_command", lambda command: None)

    result = await autostart.ensure_local_ioa_running(
        IOAConfig(base_url="http://127.0.0.1:19100", command="missing-ioa")
    )

    assert result is None
    assert "missing-ioa" in caplog.text


@pytest.mark.asyncio
async def test_ensure_local_ioa_running_returns_pydantic_process_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FakeProcess(pid=4242)
    probes = 0

    async def available(base_url: str, *, timeout: float = 1.0) -> bool:
        nonlocal probes
        probes += 1
        return probes >= 2

    async def spawn(
        command_path: str,
        endpoint: autostart.LocalIoaEndpoint,
        *,
        access_key: str | None = None,
    ):
        assert command_path == "ioa-bin"
        assert endpoint.base_url == "http://127.0.0.1:19100"
        assert isinstance(access_key, str) and access_key
        return process

    monkeypatch.setattr(autostart, "is_ioa_available", available)
    monkeypatch.setattr(autostart, "_resolve_command", lambda command: "ioa-bin")
    monkeypatch.setattr(autostart, "_spawn_ioa", spawn)
    monkeypatch.setattr(autostart.asyncio, "sleep", _sleep_noop)

    handle = await autostart.ensure_local_ioa_running(
        IOAConfig(base_url="http://127.0.0.1:19100")
    )

    assert isinstance(handle, autostart.ManagedIoaProcess)
    assert handle.pid == 4242
    assert probes == 2

    await handle.stop()
    assert process.terminated is True


@pytest.mark.asyncio
async def test_ensure_local_ioa_running_stops_process_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FakeProcess(pid=5252)
    times = iter([0.0, 1.0])

    async def unavailable(base_url: str, *, timeout: float = 1.0) -> bool:
        return False

    async def spawn(
        command_path: str,
        endpoint: autostart.LocalIoaEndpoint,
        *,
        access_key: str | None = None,
    ):
        assert isinstance(access_key, str) and access_key
        return process

    monkeypatch.setattr(autostart, "is_ioa_available", unavailable)
    monkeypatch.setattr(autostart, "_resolve_command", lambda command: "ioa-bin")
    monkeypatch.setattr(autostart, "_spawn_ioa", spawn)
    monkeypatch.setattr(autostart, "time", SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(autostart.asyncio, "sleep", _sleep_noop)

    result = await autostart.ensure_local_ioa_running(
        IOAConfig(base_url="http://127.0.0.1:19100", startup_timeout=0.1)
    )

    assert result is None
    assert process.terminated is True


class _FakeProcess(SimpleNamespace):
    pid: int
    returncode: int | None
    terminated: bool
    killed: bool

    def __init__(self, *, pid: int) -> None:
        super().__init__(
            pid=pid,
            returncode=None,
            terminated=False,
            killed=False,
        )

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode or 0


async def _sleep_noop(delay: float) -> None:
    return None
