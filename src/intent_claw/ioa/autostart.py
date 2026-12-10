"""Local IOA service auto-start helpers for the gateway."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field

from intent_config import IOAConfig

log = logging.getLogger(__name__)


class LocalIoaEndpoint(BaseModel):
    """A loopback IOA endpoint that this process is allowed to manage."""

    model_config = ConfigDict(frozen=True)

    base_url: str
    host: str
    port: int = Field(ge=1, le=65535)


class ManagedIoaProcess(BaseModel):
    """Process handle for an IOA server started by this gateway."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    endpoint: LocalIoaEndpoint
    process: Any

    @property
    def pid(self) -> int | None:
        return getattr(self.process, "pid", None)

    async def stop(self) -> None:
        if getattr(self.process, "returncode", None) is not None:
            return
        self.process.terminate()
        try:
            await asyncio.wait_for(self.process.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            self.process.kill()
            await self.process.wait()


def local_ioa_endpoint(base_url: str) -> LocalIoaEndpoint | None:
    """Return a manageable local endpoint, or None for remote/unsupported URLs."""
    value = str(base_url or "").strip().rstrip("/")
    if not value:
        return None

    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return None

    if parsed.scheme != "http" or port is None:
        return None
    host = parsed.hostname or ""
    if not _is_loopback_host(host):
        return None

    bind_host = "127.0.0.1" if host.lower() == "localhost" else host
    if bind_host == "::1":
        bind_host = "127.0.0.1"
    return LocalIoaEndpoint(
        base_url=f"http://{_format_host(bind_host)}:{port}",
        host=bind_host,
        port=port,
    )


async def is_ioa_available(base_url: str, *, timeout: float = 1.0) -> bool:
    """Probe the native IOA API without using environment proxies."""
    try:
        async with httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            trust_env=False,
        ) as client:
            response = await client.get("/health")
        return response.status_code == 200
    except Exception:
        return False


async def ensure_local_ioa_running(config: IOAConfig) -> ManagedIoaProcess | None:
    """Start a local IOA server when configured and not already reachable.

    Returns a process handle only when this function started a new process. If
    IOA is already running, configured as a remote service, disabled, or cannot
    be started, returns None and leaves gateway startup unblocked.

    When auto-starting, auto-generates an access-key if none is configured,
    then registers to obtain a token. Both values are written back into
    ``config`` so downstream IOAClient instances pick them up automatically.
    """
    base_url = config.base_url.strip().rstrip("/")
    endpoint = local_ioa_endpoint(base_url)
    if endpoint is None:
        return None

    if not config.auto_start:
        return None

    if await is_ioa_available(endpoint.base_url):
        if not config.token and config.access_key:
            token = await _auto_register(endpoint.base_url, config.access_key)
            if token:
                config.token = token
                log.info("Registered Aide IOA token at %s", endpoint.base_url)
        log.info("IOA is already available at %s", endpoint.base_url)
        return None

    command = config.command.strip() or "ioa"
    command_path = _resolve_command(command)
    if command_path is None:
        log.warning(
            "IOA is configured at %s but command %r was not found on PATH; "
            "checkpoint and handoff IOA features will stay disconnected.",
            endpoint.base_url,
            command,
        )
        return None

    access_key = (config.access_key or "").strip()
    if not access_key:
        access_key = secrets.token_hex(32)
        config.access_key = access_key

    timeout = config.startup_timeout or 10.0
    process = await _spawn_ioa(command_path, endpoint, access_key=access_key)
    deadline = time.monotonic() + max(timeout, 0.1)
    while time.monotonic() < deadline:
        if process.returncode is not None:
            log.warning(
                "IOA process exited before becoming ready at %s (exit=%s)",
                endpoint.base_url,
                process.returncode,
            )
            return None
        if await is_ioa_available(endpoint.base_url):
            token = await _auto_register(endpoint.base_url, access_key)
            if token:
                config.token = token
            log.info(
                "Started IOA at %s (pid=%s)",
                endpoint.base_url,
                process.pid,
            )
            return ManagedIoaProcess(endpoint=endpoint, process=process)
        await asyncio.sleep(0.25)

    handle = ManagedIoaProcess(endpoint=endpoint, process=process)
    await handle.stop()
    log.warning("Timed out waiting for IOA at %s", endpoint.base_url)
    return None


async def _auto_register(base_url: str, access_key: str) -> str:
    """Register with the local IOA server and return the token."""
    try:
        async with httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=5.0,
            trust_env=False,
        ) as client:
            resp = await client.post(
                "/auth/register",
                json={"name": "aide-gateway", "access_key": access_key, "meta": {}},
            )
            resp.raise_for_status()
            return resp.json().get("token", "")
    except Exception as exc:
        log.warning("IOA auto-register failed: %s", exc)
        return ""


def _resolve_command(command: str) -> str | None:
    path = Path(command).expanduser()
    if path.is_file():
        return str(path)

    found = shutil.which(command)
    if found:
        return found

    if Path(command).name == command:
        for base in _candidate_venv_bin_dirs():
            candidate = base / command
            if sys.platform == "win32" and candidate.suffix.lower() != ".exe":
                candidate = candidate.with_suffix(".exe")
            if candidate.is_file():
                return str(candidate)

    return None


def _candidate_venv_bin_dirs() -> list[Path]:
    """Return likely script directories for the active Python environment."""
    dirs: list[Path] = []
    executable = Path(sys.executable).resolve()
    dirs.append(executable.parent)

    virtual_env = str(getattr(sys, "prefix", "") or "").strip()
    if virtual_env:
        dirs.append(
            Path(virtual_env) / ("Scripts" if sys.platform == "win32" else "bin")
        )

    env_virtual_env = str(os.environ.get("VIRTUAL_ENV", "")).strip()
    if env_virtual_env:
        dirs.append(
            Path(env_virtual_env) / ("Scripts" if sys.platform == "win32" else "bin")
        )

    unique: list[Path] = []
    seen: set[str] = set()
    for path in dirs:
        key = str(path).lower() if sys.platform == "win32" else str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


async def _spawn_ioa(
    command_path: str,
    endpoint: LocalIoaEndpoint,
    *,
    access_key: str = "",
) -> asyncio.subprocess.Process:
    kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    args = [
        command_path,
        "--url",
        endpoint.base_url,
        "serve",
        "--access-key",
        access_key,
    ]
    return await asyncio.create_subprocess_exec(*args, **kwargs)


def _is_loopback_host(host: str) -> bool:
    value = host.strip().strip("[]").lower()
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _format_host(host: str) -> str:
    value = host.strip().strip("[]")
    if ":" in value:
        return f"[{value}]"
    return value
