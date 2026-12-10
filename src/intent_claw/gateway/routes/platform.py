"""Platform-level endpoints — health check and execution."""

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from intent_claw.gateway.deps import get_gateway
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.models.execution import ExecutionRequest

platform_router = APIRouter(tags=["platform"])
_start_time = time.monotonic()


class ExecuteBody(BaseModel):
    request: ExecutionRequest
    wait: bool = True
    queue_timeout: float | None = None
    execution_timeout: float | None = None
    as_input: bool = False
    publish_event: bool = True


@platform_router.get("/health")
async def health():
    return {"status": "ok", "uptime": time.monotonic() - _start_time}


@platform_router.post("/api/execute")
async def execute(
    body: ExecuteBody,
    gateway: ExecutionGateway = Depends(get_gateway),
):
    workspace = gateway.default_workspace
    if not workspace:
        raise HTTPException(409, "No default workspace configured for this worker")
    try:
        if body.as_input:
            result = await gateway.submit_input(
                body.request,
                workspace=workspace,
                wait=body.wait,
                queue_timeout=body.queue_timeout,
                execution_timeout=body.execution_timeout,
                publish_event=body.publish_event,
            )
        else:
            result = await gateway.deliver(
                body.request,
                workspace=workspace,
                wait=body.wait,
                queue_timeout=body.queue_timeout,
                execution_timeout=body.execution_timeout,
            )
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    return {"accepted": True, "response": result.model_dump(mode="json") if result else None}
