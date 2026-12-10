# Prompt Management

`intent-claw` uses an explicit prompt inventory. Prompt files under
`resources/prompts/` are not implicitly active just because they exist on disk.

## Prompt Classes

- `system_asset`: file-backed sections consumed by `ContextBuilder`
- `template`: Jinja-rendered prompts used by internal workflows and tools

Each prompt must be declared in
`src/intent_claw/agent/resources.py` with:

- its runtime kind
- its consumer
- whether it should be seeded into managed prompt resources

## Override Precedence

Both system assets and Jinja templates resolve prompt files in the same order:

1. `{config_root}/prompts`
2. `{resource_root}/prompts`
3. `resources/prompts`

This keeps file-backed system prompts and rendered templates aligned.

## Managed Prompt Seeding

Only prompts marked `managed=True` in the inventory are copied into the managed
resource root. Internal-only templates should stay builtin unless there is a
clear operator customization need.

## Adding or Removing Prompts

- Add the `.md` file under `resources/prompts/`
- Register it in `resources.py`
- Add or update a consumer test
- If it should be operator-overridable, mark it as `managed=True`

If a prompt no longer has a runtime consumer, remove both the file and its
inventory entry in the same change.
