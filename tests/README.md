# Aide Test Layout

`tests/` now follows the same layered convention used in `mapping/src/tests`.

## Layers

- `tests/unit/`
  Deterministic, isolated tests. No real network, SDK, Docker, or external process dependency.
- `tests/integration/`
  In-process multi-component tests using the current runtime, CLI, gateway, store, or workspace stack.
- `tests/live/`
  Real-provider and real-system verification. These stay skipped by default.
- `tests/harness/`
  Shared fixtures and live helpers.
- `tests/resource/`
  Static test data and sandbox fixtures.
- `tests/suites/`
  Suite definitions for curated runs.
- `tests/benchmark/`
  Non-default performance checks.

## Defaults

Default `pytest` skips `slow`, `live`, `manual`, and `benchmark`.

```powershell
pytest
pytest tests/unit
pytest tests/integration
pytest tests/live -m live -rs
pytest --collect-only
```

## Import Shims

These convenience imports remain available:

- `from fixtures import ...`
- `from live_support import ...`

These are thin wrappers over `tests.harness.*`.
