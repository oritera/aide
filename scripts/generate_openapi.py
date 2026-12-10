#!/usr/bin/env python3
"""Generate openapi.json from the intent-claw gateway FastAPI app.

Usage:
    cd aide && python scripts/generate_openapi.py

Output:
    openapi.json  (in project root)
"""

import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
SRC_DIR = PROJECT_ROOT / "src"
OUTPUT_FILE = PROJECT_ROOT / "openapi.json"


def _fix_dangling_refs(schema: dict) -> None:
    """Find all $ref targets, detect missing schemas, and create aliases.

    Pydantic v2 may emit refs like ``SomeModel-Input__1`` without a definition.
    We look for the closest matching base schema and create a copy.
    """
    text = json.dumps(schema)
    all_refs = set(re.findall(r'#/components/schemas/([^"]+)', text))
    schemas = schema.setdefault("components", {}).setdefault("schemas", {})
    existing = set(schemas.keys())
    missing = all_refs - existing

    for ref_name in sorted(missing):
        base = re.sub(r"-Input__\d+$", "", ref_name)
        class_name = base.rsplit("__", 1)[-1] if "__" in base else base

        candidate = None
        for name in existing:
            if name == class_name or name == base:
                candidate = name
                break

        if candidate:
            schemas[ref_name] = schemas[candidate].copy()
            print(f"  Fixed dangling ref: {ref_name} -> {candidate}")
        else:
            schemas[ref_name] = {"type": "object", "additionalProperties": True}
            print(f"  WARNING: no base schema found for {ref_name}, created permissive fallback")


def generate():
    sys.path.insert(0, str(SRC_DIR))

    # Build a minimal FastAPI app with only the routers — no runtime deps needed.
    from fastapi import FastAPI

    from intent_claw.gateway.routes import (
        platform_router,
        workspace_router,
        skill_router,
        pattern_router,
        cron_router,
        resource_router,
        webhook_router,
        registry_router,
        task_router,
        memory_router,
        config_router,
        ioa_router,
    )
    from intent_claw.ingress.routes import ingress_router
    from intent_claw.connector.routes import connector_router

    app = FastAPI(title="intent-claw gateway")
    for r in (
        platform_router, workspace_router,
        skill_router, pattern_router, cron_router,
        resource_router, webhook_router, registry_router,
        task_router, memory_router, config_router, ioa_router,
        ingress_router, connector_router,
    ):
        app.include_router(r)

    openapi_schema = app.openapi()
    _fix_dangling_refs(openapi_schema)

    OUTPUT_FILE.write_text(
        json.dumps(openapi_schema, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"OpenAPI spec written to {OUTPUT_FILE} ({len(json.dumps(openapi_schema))} bytes)")
    print(f"  Paths: {len(openapi_schema.get('paths', {}))}")
    print(f"  Schemas: {len(openapi_schema.get('components', {}).get('schemas', {}))}")


if __name__ == "__main__":
    generate()
