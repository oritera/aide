"""Docker runner for sandboxed Aide workers.

This is intentionally worker-level: the host process starts a container that
runs ``aide worker`` inside it.  The host does not proxy individual MTP
instances into the sandbox because MTP runtime memory is process-local.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import socket
from pathlib import Path
from typing import TYPE_CHECKING

from intent_claw.models.sandbox import ExecResult, SandboxConfig, WorkspaceMount

if TYPE_CHECKING:
    from intent_config import AideConfig


class DockerWorkerSandbox:
    """Build and run a full Aide worker inside Docker."""

    def __init__(
        self,
        *,
        repo_root: Path | None = None,
        config_path: Path | None = None,
    ) -> None:
        self.repo_root = (repo_root or Path(__file__).resolve().parents[3]).resolve()
        self.config_path = config_path.resolve() if config_path is not None else None

    async def _run(self, *args: str) -> ExecResult:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            *args,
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
    def container_id(workspace: Path, config: SandboxConfig) -> str:
        digest = hashlib.sha256(str(workspace.resolve()).encode()).hexdigest()[:12]
        return f"{config.container_prefix}-worker-{digest}"

    @staticmethod
    def image_tag(config: SandboxConfig) -> str:
        base_tag = config.image_tag()
        if ":" in base_tag:
            prefix, digest = base_tag.rsplit(":", 1)
        else:
            prefix, digest = base_tag, "latest"
        return f"{prefix}-worker:{digest}"

    async def build_image(self, config: SandboxConfig) -> str:
        """Build the reusable worker image if it does not already exist."""
        tag = self.image_tag(config)
        inspect = await self._run("image", "inspect", tag)
        if inspect.exit_code == 0:
            return tag

        dockerfile = self.repo_root / "Dockerfile"
        if not dockerfile.exists():
            raise RuntimeError(f"Dockerfile not found at {dockerfile}")

        cmd = [
            "build",
            "-f",
            str(dockerfile),
            "-t",
            tag,
            "--build-arg",
            f"PYTHON_BASE_IMAGE={config.image}",
            "--build-arg",
            f"AIDE_PIP_INSTALL_PREFIX={config.pip_install_prefix}",
        ]
        if config.packages:
            cmd += [
                "--build-arg",
                f"AIDE_APT_PACKAGES={' '.join(config.packages)}",
            ]
        if config.setup_commands:
            cmd += [
                "--build-arg",
                f"AIDE_SETUP_COMMANDS={' && '.join(config.setup_commands)}",
            ]
        cmd.append(str(self.repo_root))

        result = await self._run(*cmd)
        if result.exit_code != 0:
            raise RuntimeError(f"Worker sandbox image build failed: {result.stderr}")
        return tag

    def docker_run_cmd(
        self,
        *,
        container_id: str,
        image: str,
        workspace: Path,
        workspace_name: str = "",
        data_root: Path,
        runtime_config: "AideConfig",
        sandbox_config: SandboxConfig,
        max_threads: int,
        message: str = "",
        host: str = "",
        port: int = 0,
        gateway: str = "",
    ) -> list[str]:
        """Return the docker command for foreground worker execution."""
        mount_mode = sandbox_config.workspace_mount
        if mount_mode == WorkspaceMount.NONE:
            raise ValueError("sandboxed worker requires a workspace mount")

        ro = ":ro" if mount_mode == WorkspaceMount.RO else ""
        bind_host = host or "127.0.0.1"
        container_host = "0.0.0.0" if port else ""

        cmd = [
            "run",
            "--name",
            container_id,
            "-w",
            "/workspace",
            "-v",
            f"{workspace.resolve()}:/workspace{ro}",
            "-v",
            f"{data_root.resolve()}:/data/intent",
            "-v",
            f"{self.repo_root}:/app:ro",
            "-e",
            "AIDE_DATA_ROOT=/data/intent",
            "-e",
            "AIDE_SANDBOX_ENABLED=false",
            "-e",
            "AIDE_SANDBOX_WORKER=true",
            "-e",
            f"AIDE_TASK_POOL_MAX_CONCURRENT={max(1, int(max_threads))}",
        ]

        if port:
            cmd += ["--rm"]
            cmd += ["-p", f"{bind_host}:{port}:8000"]
        else:
            cmd += ["--rm"]

        if sandbox_config.network_disabled:
            cmd += ["--network", "none"]

        for key, value in self._runtime_env(runtime_config).items():
            cmd += ["-e", f"{key}={value}"]

        if not self._workspace_has_config(workspace) and self.config_path is not None:
            if self.config_path.exists():
                cmd += ["-v", f"{self.config_path}:/workspace/aide.yaml:ro"]

        cmd.append(image)
        cmd += [
            "aide",
            "worker",
            "--workspace",
            "/workspace",
            "--thread",
            str(max(1, int(max_threads))),
        ]
        if container_host:
            cmd += ["--host", container_host, "--port", "8000"]
        if workspace_name:
            cmd += ["--workspace-name", workspace_name]
        if message:
            cmd += ["--message", message]
        if gateway:
            cmd += ["--gateway", gateway]
        return cmd

    async def run_worker(
        self,
        *,
        workspace: Path,
        workspace_name: str = "",
        data_root: Path,
        runtime_config: "AideConfig",
        sandbox_config: SandboxConfig,
        max_threads: int,
        message: str = "",
        host: str = "",
        port: int = 0,
        gateway: str = "",
    ) -> int:
        """Build the image and run the sandboxed worker in the foreground."""
        image = await self.build_image(sandbox_config)
        cid = self.container_id(workspace, sandbox_config)
        cmd = self.docker_run_cmd(
            container_id=cid,
            image=image,
            workspace=workspace,
            workspace_name=workspace_name,
            data_root=data_root,
            runtime_config=runtime_config,
            sandbox_config=sandbox_config,
            max_threads=max_threads,
            message=message,
            host=host,
            port=port,
            gateway=gateway,
        )
        proc = await asyncio.create_subprocess_exec("docker", *cmd)
        try:
            return await proc.wait()
        except asyncio.CancelledError:
            proc.terminate()
            await proc.wait()
            raise

    async def start_worker_daemon(
        self,
        *,
        workspace: Path,
        workspace_name: str,
        data_root: Path,
        runtime_config: "AideConfig",
        sandbox_config: SandboxConfig,
        max_threads: int,
        host: str = "127.0.0.1",
        port: int = 0,
        gateway: str = "",
    ) -> tuple[str, str]:
        """Build the image, start the worker in the background, and return (url, container_id)."""
        image = await self.build_image(sandbox_config)
        cid = self.container_id(workspace, sandbox_config)
        bind_port = port or _find_free_port(host)
        cmd = self.docker_run_cmd(
            container_id=cid,
            image=image,
            workspace=workspace,
            workspace_name=workspace_name,
            data_root=data_root,
            runtime_config=runtime_config,
            sandbox_config=sandbox_config,
            max_threads=max_threads,
            host=host,
            port=bind_port,
            gateway=gateway,
        )
        detached_cmd = self.as_detached(cmd)
        cleanup = await self._run("rm", "-f", cid)
        if cleanup.exit_code != 0 and cleanup.stderr.strip():
            # Docker returns non-zero when the container does not exist; that is harmless.
            pass
        result = await self._run(*detached_cmd)
        if result.exit_code != 0:
            raise RuntimeError(f"Sandboxed worker failed to start: {result.stderr}")
        base_url = f"http://{host}:{bind_port}"
        await self._wait_healthy(base_url, cid)
        return base_url, cid

    @staticmethod
    def as_detached(cmd: list[str]) -> list[str]:
        """Convert a foreground docker run command to detached mode."""
        result = [arg for arg in cmd if arg != "--rm"]
        result[1:1] = ["-d"]
        return result

    async def cleanup(self, container_id: str) -> None:
        await self._run("rm", "-f", container_id)

    async def is_running(self, container_id: str) -> bool:
        result = await self._run("inspect", "-f", "{{.State.Running}}", container_id)
        return result.stdout.strip() == "true"

    async def _wait_healthy(
        self,
        base_url: str,
        container_id: str,
        *,
        retries: int = 60,
    ) -> None:
        import httpx

        last_error: Exception | None = None
        async with httpx.AsyncClient(timeout=2.0) as client:
            for _ in range(retries):
                await asyncio.sleep(1)
                try:
                    response = await client.get(f"{base_url}/health")
                    if response.status_code == 200:
                        return
                except Exception as exc:
                    last_error = exc
        raise RuntimeError(
            f"Sandboxed worker {container_id} not healthy at {base_url}: {last_error}",
        )

    @staticmethod
    def _workspace_has_config(workspace: Path) -> bool:
        return (
            (workspace / "aide.yaml").exists()
            or (workspace / ".aide" / "aide.yaml").exists()
        )

    @staticmethod
    def _runtime_env(config: "AideConfig") -> dict[str, str]:
        provider = config.providers["default"]
        env: dict[str, str] = {
            "AIDE_PROVIDER": provider.provider,
            "AIDE_MODEL": provider.model,
            "AIDE_MAX_RETRIES": str(provider.max_retries),
        }
        if provider.api_key:
            env["AIDE_API_KEY"] = provider.api_key
        if provider.base_url:
            env["AIDE_BASE_URL"] = provider.base_url

        # Preserve common executor/provider env vars when the host relies on
        # environment injection instead of persisted config.
        for key in (
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "OPENAI_MODEL",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_BASE_URL",
            "CODEX_HOME",
        ):
            value = os.environ.get(key)
            if value:
                env.setdefault(key, value)
        return env


def _find_free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])
