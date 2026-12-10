"""Worker registry endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from intent_claw.gateway.deps import get_worker_registry
from intent_claw.worker.connection import WorkerInfo
from intent_claw.worker.registry import WorkerRegistry

worker_router = APIRouter(tags=["workers"])


@worker_router.get("/workers", response_model=list[WorkerInfo])
async def list_workers(
    registry: WorkerRegistry = Depends(get_worker_registry),
) -> list[WorkerInfo]:
    return registry.list_workers()
