"""Docker-based sandbox implementation — runs full MTP + intent_claw tools in container."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tempfile
from pathlib import Path

from intent_claw.models.sandbox import ExecResult, SandboxConfig, WorkspaceMount
from intent_config.paths import AIDE_CONTAINER_CONFIG_PATH
from intent_claw.sandbox.base import Sandbox

log = logging.getLogger(__name__)

# ── Container entry point script ─────────────────────────────────────
# Embedded as a string constant, written to build context at image build time.
# This script is the container's entrypoint — it loads intent_claw tools
# into MTP's registry and starts the API server with workspace context.

_ENTRY_SCRIPT = '''"""Sandbox container entry: MTP API with intent_claw tools."""
import sys
from pathlib import Path

# 1. Load config
config_path = Path("''' + AIDE_CONTAINER_CONFIG_PATH + '''")
config = None
if config_path.exists():
    from intent_config import ConfigManager
    cm = ConfigManager()
    config = cm.load_config(config_path)

# 2. Load tools using the same namespace/toolset mechanism as the host
from mtp.infra import set_context_registry

registry = None

try:
    from intent_claw.tool_manager import WorkspaceToolManager
    from intent_config import AideConfig

    workspace = Path("/workspace")
    runtime_config = config if config is not None else AideConfig()
    registry = WorkspaceToolManager._create_isolated_registry()

    default_resource_names = WorkspaceToolManager._default_tool_resource_names()
    default_locations = set(WorkspaceToolManager._registry_tool_locations(registry))
    for resource_name in WorkspaceToolManager._all_builtin_tool_resource_names():
        before = WorkspaceToolManager._registry_tool_locations(registry)
        WorkspaceToolManager._load_tool_resources(registry, [resource_name])
        if resource_name in default_resource_names:
            default_locations.update(WorkspaceToolManager._registry_tool_locations(registry) - before)

    enabled_toolsets = WorkspaceToolManager._toolsets_from_locations(default_locations)
    enabled_toolsets.update(WorkspaceToolManager._read_workspace_toolsets(workspace))
    local_locations = WorkspaceToolManager._load_workspace_local_tools(workspace, registry)
    enabled_toolsets.update(WorkspaceToolManager._toolsets_from_locations(local_locations))
    registry = WorkspaceToolManager._build_filtered_registry(runtime_config, registry, enabled_toolsets)
except Exception as e:
    print(f"Warning: tool loading error: {e}", file=sys.stderr)
    from intent_core.runtime.builtin_registry import clone_builtin_registry
    registry = clone_builtin_registry()

set_context_registry(registry)

# 3. Build API adapter with the loaded registry
from mtp.adapters.api import APIAdapter

# 4. Set workspace context for tool resolution
from intent_claw.tools.context import ToolContext

workspace = Path("/workspace")
project = Path("/project") if Path("/project").exists() else workspace
if config is not None:
    ws_cfg = config.claw.workspace
    if ws_cfg:
        workspace = Path(ws_cfg).expanduser()
ctx = ToolContext(workspace=workspace, project_root=project)

# 5. API with context middleware
adapter = APIAdapter(registry=registry)
app = adapter.app()

from starlette.middleware.base import BaseHTTPMiddleware
from mtp.infra import set_context_registry as _set_reg, reset_context_registry as _reset_reg

class _WorkspaceMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        ws_token = ctx.apply()
        reg_token = _set_reg(registry)
        try:
            return await call_next(request)
        finally:
            _reset_reg(reg_token)
            ToolContext.restore(ws_token)

app.add_middleware(_WorkspaceMiddleware)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
'''


class DockerSandbox(Sandbox):
    """Manages Docker containers with full MTP + intent_claw tool support."""

    def __init__(
        self,
        workspace: Path,
        *,
        project_root: Path | None = None,
        config_path: Path | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.project_root = (project_root or workspace).resolve()
        self._config_path = config_path
        self._containers: dict[str, bool] = {}
        self._container_urls: dict[str, str] = {}

    async def _run(self, *args: str) -> ExecResult:
        proc = await asyncio.create_subprocess_exec(
            "docker", *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        return ExecResult(
            stdout=stdout.decode(errors="replace"),
            stderr=stderr.decode(errors="replace"),
            exit_code=proc.returncode if proc.returncode is not None else 0,
        )

    @staticmethod
    def _publish_arg(config: SandboxConfig, *, dynamic: bool = False) -> str:
        if dynamic or config.mtp_port <= 0:
            return "8000"
        return f"{config.mtp_port}:8000"

    @staticmethod
    def _is_port_allocation_error(stderr: str) -> bool:
        lowered = stderr.lower()
        return "port is already allocated" in lowered or "address already in use" in lowered

    def _docker_run_cmd(
        self,
        container_id: str,
        config: SandboxConfig,
        *,
        image: str,
    ) -> list[str]:
        cmd = [
            "run", "-d",
            "--name", container_id,
            # Publish to localhost only with a random port.
            # This ensures the API is NOT reachable from external networks
            # while remaining accessible from the host process.
            "-p", "127.0.0.1::8000",
        ]

        # Workspace data mount (sessions, memory, db)
        mount_mode = config.workspace_mount
        if mount_mode != WorkspaceMount.NONE:
            ro = ":ro" if mount_mode == WorkspaceMount.RO else ""
            cmd += ["-v", f"{self.workspace}:/workspace{ro}"]

        # Project root mount (source code, read-only)
        if self.project_root != self.workspace:
            cmd += ["-v", f"{self.project_root}:/project:ro"]

        # ── Dynamic code mounts (replaces COPY in Dockerfile) ──
        # Source packages (intent_claw, intent_core, intent_config)
        src_root = Path(__file__).resolve().parent.parent.parent  # src/
        cmd += ["-v", f"{src_root}:/app/src:ro"]

        # Resources catalog (tools, skills, prompts, etc.)
        resources_dir = src_root.parent / "resources"
        if resources_dir.exists():
            cmd += ["-v", f"{resources_dir}:/app/resources:ro"]

        # Entry script — write to a temp file that lives until container stops.
        # We use the build_ctx-independent approach: write once to a known location.
        entry_path = src_root.parent / ".sandbox_entry.py"
        entry_path.write_text(_ENTRY_SCRIPT, encoding="utf-8")
        cmd += ["-v", f"{entry_path}:/app/_sandbox_entry.py:ro"]

        # Config file mount (read-only) — container entry reads from /app/aide.yaml
        if self._config_path and self._config_path.exists():
            cmd += ["-v", f"{self._config_path}:{AIDE_CONTAINER_CONFIG_PATH}:ro"]

        # Global data mount (~/.aide for intent.db)
        global_root = Path(config.global_data_root).expanduser().resolve()
        if global_root.exists():
            cmd += ["-v", f"{global_root}:/data/intent"]

        if config.network_disabled:
            cmd += ["--network", "none"]

        cmd += ["-w", "/workspace"]
        cmd += [image, config.python_bin, "/app/_sandbox_entry.py"]
        return cmd

    async def _published_host_port(self, container_id: str) -> int:
        """Resolve the random localhost port published for container port 8000."""
        result = await self._run("port", container_id, "8000/tcp")
        if result.exit_code != 0:
            raise RuntimeError(
                f"Failed to resolve published port for {container_id}: {result.stderr}",
            )
        for line in result.stdout.splitlines():
            match = re.search(r":(\d+)\s*$", line.strip())
            if match is not None:
                return int(match.group(1))
        raise RuntimeError(
            f"Container {container_id} did not publish port for 8000/tcp",
        )

    async def ensure_ready(self, container_id: str, config: SandboxConfig) -> str:
        """Start sandbox container and return its base URL.

        The container API is published on ``127.0.0.1:<random>`` — reachable
        only from the local machine, never from external networks.

        Returns:
            Base URL like ``http://127.0.0.1:49152``.
        """
        if await self.is_running(container_id):
            cached = self._container_urls.get(container_id)
            if cached:
                return cached
            port = await self._published_host_port(container_id)
            url = f"http://127.0.0.1:{port}"
            self._container_urls[container_id] = url
            return url

        await self._run("rm", "-f", container_id)

        image = await self.build_image(config)
        log.info("Using sandbox image: %s", image)

        result = await self._run(*self._docker_run_cmd(
            container_id, config, image=image,
        ))
        if result.exit_code != 0:
            raise RuntimeError(f"Failed to start container: {result.stderr}")

        try:
            port = await self._published_host_port(container_id)
            base_url = f"http://127.0.0.1:{port}"
            self._containers[container_id] = True
            self._container_urls[container_id] = base_url
            await self._wait_healthy(container_id, base_url)
            return base_url
        except Exception:
            await self.cleanup(container_id)
            raise

    async def _wait_healthy(self, container_id: str, base_url: str, retries: int = 30) -> None:
        """Poll until MTP API responds on the container's internal IP."""
        import aiohttp

        url = f"{base_url}/docs"
        last_error: aiohttp.ClientError | asyncio.TimeoutError | None = None
        last_status: int | None = None
        timeout = aiohttp.ClientTimeout(total=2)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for attempt in range(1, retries + 1):
                await asyncio.sleep(1)
                try:
                    async with session.get(url) as response:
                        if response.status == 200:
                            log.info("Container %s healthy at %s", container_id, base_url)
                            return
                        last_status = response.status
                except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    last_error = exc
                    log.debug(
                        "Health check attempt %s/%s for %s failed",
                        attempt, retries, container_id, exc_info=True,
                    )

        if last_error is not None:
            raise RuntimeError(
                f"Container {container_id} not healthy after {retries}s; "
                f"last error: {type(last_error).__name__}: {last_error}",
            ) from last_error
        if last_status is not None:
            raise RuntimeError(
                f"Container {container_id} not healthy after {retries}s; "
                f"last HTTP status: {last_status}",
            )
        raise RuntimeError(
            f"Container {container_id} not healthy after {retries}s",
        )

    async def exec(self, container_id: str, command: str) -> ExecResult:
        return await self._run("exec", container_id, "sh", "-c", command)

    async def cleanup(self, container_id: str) -> None:
        await self._run("stop", container_id)
        await self._run("rm", "-f", container_id)
        self._containers.pop(container_id, None)
        self._container_urls.pop(container_id, None)

    async def is_running(self, container_id: str) -> bool:
        result = await self._run(
            "inspect", "-f", "{{.State.Running}}", container_id,
        )
        return result.stdout.strip() == "true"

    async def build_image(self, config: SandboxConfig, *, src_root: Path | None = None) -> str:
        """Build sandbox image with pip runtime dependencies only.

        Source code (intent_claw, intent_core, intent_config) and resources
        are NOT baked into the image — they are volume-mounted at container
        start time (see ``_docker_run_cmd``).  This means code edits take
        effect immediately without an image rebuild.

        Args:
            config: Sandbox configuration.
            src_root: Root of the src/ directory containing mtp/.
                      If None, auto-detected from this file's location.
        """
        tag = config.image_tag()

        result = await self._run("image", "inspect", tag)
        if result.exit_code == 0:
            return tag

        if src_root is None:
            src_root = Path(__file__).resolve().parent.parent.parent  # src/
        mtp_src = src_root / "mtp"

        if not (mtp_src / "pyproject.toml").exists():
            raise RuntimeError(f"MTP source not found at {mtp_src}")

        aide_root = src_root.parent
        has_aide_pkg = (aide_root / "pyproject.toml").exists()

        with tempfile.TemporaryDirectory() as build_ctx:
            build_path = Path(build_ctx)
            _ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git")

            # Only mtp needs to be in the build context (pip-installed)
            shutil.copytree(mtp_src, build_path / "mtp", dirs_exist_ok=True, ignore=_ignore)

            # Dockerfile — runtime deps only, no source code
            lines = [f"FROM {config.image}"]

            for setup_cmd in config.setup_commands:
                lines.append(f"RUN {setup_cmd}")

            if config.packages:
                pkgs = " ".join(config.packages)
                lines.append(f"RUN apt-get update && apt-get install -y {pkgs} && rm -rf /var/lib/apt/lists/*")

            # Install mtp (standalone package)
            lines.append("COPY mtp /tmp/mtp")
            lines.append(f"RUN {config.pip_install_prefix} /tmp/mtp uvicorn[standard] fastapi && rm -rf /tmp/mtp")

            # Install runtime deps for intent_claw tools (code itself is volume-mounted)
            if has_aide_pkg:
                lines.append("ENV PYTHONPATH=/app/src:$PYTHONPATH")
                lines.append(
                    f"RUN {config.pip_install_prefix}"
                    " pydantic pydantic-settings pydantic-ai pydantic-graph"
                    " pyyaml sqlmodel sqlalchemy jinja2 aiohttp"
                    " apscheduler loguru nbformat httpx rich typer"
                    " python-dotenv anyio greenlet"
                )

            lines.append("WORKDIR /workspace")
            (build_path / "Dockerfile").write_text("\n".join(lines) + "\n", encoding="utf-8")

            proc = await asyncio.create_subprocess_exec(
                "docker", "build", "-t", tag, str(build_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"Image build failed: {stderr.decode()}")

        log.info("Built sandbox image %s", tag)
        return tag
