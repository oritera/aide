---
name: mtp
description: "MTP python_exec runtime: zero-ceremony anonymous instances with automatic id echo, optional named lanes, persistent in-memory state, background jobs, tool discovery"
always: true
---
# MTP — Meta Tooling Protocol

You interact with the workspace through four MCP tools:

- `python_exec(code: str, instance_id: str | None = None, notebook_path: str | None = None, timeout: float | None = 120.0) -> BlockingOutput` — run Python. `instance_id` is optional; if omitted a fresh instance is auto-created and its id is echoed back in `BlockingOutput.instance_id`.
- `new_instance(id: str | None = None, description: str = "", notebook_path: str | None = None) -> str` — explicitly create a named instance. If `id` is already in use, raises; omit to get a fresh uuid.
- `list_instances() -> list[InstanceInfo]` — inspect currently registered instances. Each entry has `id`, `description`, `busy`, `job_count`, `notebook_path`.
- `close_instance(instance_id: str) -> bool` — release an instance (kills its background jobs too).

Every built-in function (fs, memory, cron, `job_start`, `shell`, …) is already registered inside every instance — no imports needed.

## Instance Lifecycle

### Zero-ceremony (recommended for single-thread work)

The smallest useful call is just `python_exec(code=...)`. The first call auto-creates an instance; subsequent calls reuse it by echoing back the id:

```python
out = python_exec(code="x = 42")
iid = out.instance_id                       # uuid, e.g. 'd53a2ae2...'
python_exec(code="x * 2", instance_id=iid)  # → result=84 (x is still in memory)
```

### Named lanes (when you want multiple parallel instances)

When you're juggling several independent contexts — exploration vs. build, two branches of analysis, a long-running worker — create named instances so `list_instances()` tells you what each is for:

```python
new_instance(id="explore", description="scanning the API surface")
new_instance(id="build",   description="running tests and lints")

python_exec(code="paths = glob('src/**/*.py')", instance_id="explore")
python_exec(code="j = job_start(shell('pytest -q'))", instance_id="build")
```

If the id is already taken, `new_instance` raises — pick another or reuse the existing one directly via `python_exec(instance_id="explore", ...)`.

### Lost track of an id?

`list_instances()` returns the full registry with descriptions and live-state flags:

```python
for info in list_instances():
    print(info.id, info.description, "busy=", info.busy, "jobs=", info.job_count)
```

## Persistent Instance Memory

MTP runs all `python_exec` calls inside a persistent IPython shell per `instance_id`. **Variables, objects, and loaded data stay in that Python process across calls.** They do not re-enter your context window.

Read a large file once, parse it once, and every subsequent call against the same `instance_id` can reference the in-memory object directly — no re-reading, no re-parsing, no token cost for carrying data between steps.

```python
# Call 1 — read and parse (data stays in instance memory, not in context)
import json
raw = read("configs/large_settings.json")
settings = json.loads(raw)
len(settings["rules"])                       # → 2847
```

```python
# Call 2 — settings is still in memory, reference it directly
critical = [r for r in settings["rules"] if r["severity"] == "error"]
len(critical)                                # → 312
```

```python
# Call 3 — still available
write("critical_rules.json", json.dumps(critical, indent=2))
```

The same holds for any Python object: DataFrames, parsed ASTs, compiled regexes, database connections, intermediate results. The instance is your working memory — use it naturally across as many calls as you need.

## Long-Running Work: `job_*`

For anything that takes more than a few seconds — installs, tests, network probes, CPU crunching, long analyses — don't block a cell on it. Start a **job**: a background task that runs on a shared async runtime and reports progress through structured events you can read from any instance.

A job has **one type, `Job`**, whose fields mutate live as the task progresses. The same `Job` instance is always returned — you hold a reference, read `j.running`, `j.progress`, `j.result` at any time.

### Shell commands

```python
j = job_start(shell("npm run build"))            # returns a live Job
job_wait(j.job_id)                                # block until done
# Shell output flows through progress as structured events:
stdout = "".join(e["chunk"] for e in j.progress if e["stream"] == "stdout")
print(j.result)                                   # {"returncode": 0}
```

### Python functions (sync)

```python
def crunch(n):
    for i in range(n):
        job_emit({"step": i, "value": i * i})     # structured progress
    return sum(i * i for i in range(n))

j = job_start(crunch, 1000)                       # positional args passthrough
# Poll live — same Job object, fields mutate:
while j.running:
    time.sleep(0.1)
    print("progress:", len(j.progress))
print("final:", j.result)                          # 332833500
```

### Python functions (async)

```python
async def watch(url):
    async for chunk in fetch(url):
        job_emit(chunk)
    return "done"

j = job_start(watch, "http://example.com/stream") # auto-detected as async
```

### Kwargs via `partial`

```python
from functools import partial
j = job_start(partial(crunch, n=1000, verbose=True))
```

### Cross-instance — `persistent=True`

```python
# Instance A
j = job_start(crunch, 1000, id="bg", persistent=True)
close_instance("A")                               # job keeps running

# Instance B (or any later cell)
j = job_get("bg")                                 # same Job object
job_wait(j.job_id)
print(j.result)
```

### Timeout (`max_runtime`)

- `max_runtime=None` or `max_runtime=0` → **unlimited** (run forever until done or cancelled)
- `max_runtime>0` → deadline in seconds; on expiry the task is cancelled and `j.timed_out=True`
- default is `600.0` (10 minutes)
- `max_runtime<0` → `ValueError`

### Structure preservation

`j.progress`, `j.result`, `j.exception` hold **real Python references**. Dicts stay dicts, tuples stay tuples, numpy arrays stay arrays, exceptions keep their `__traceback__`. No JSON flattening. If you want to serialize, do it yourself (`json.dumps`, `repr`, …).

### The API (one type, 7 functions + 1 helper)

| Call | Purpose |
|------|---------|
| `job_start(target, *args, id=None, description="", persistent=False, max_runtime=600.0)` | Schedule. Returns a live `Job`. |
| `job_get(id_or_alias)` | Look up by id or alias. Returns the same live `Job`. |
| `job_wait(id_or_alias, *, timeout=None)` | Block until finished or timeout. |
| `job_cancel(id_or_alias)` | Cancel; bounded-time return (shell killed, sync threads orphaned — CPython limit). |
| `job_list(*, done=True)` | All jobs in the process-level registry. |
| `job_emit(value)` | **Inside a job body**: append a Python object to `self.progress`. |
| `shell(cmd, *, env=None)` | Helper — wrap a shell command into an async callable you pass to `job_start`. |

### Non-blocking guarantees

- `close_instance()` is **always bounded** (≤ 3 s total) regardless of how many non-persistent jobs the instance owns — pathological jobs (uncancellable sync `while True: pass`, hung subprocesses) cannot block it.
- Calling `job_wait` / `job_cancel` from **inside an async job body** raises `RuntimeError` (would deadlock the bg loop). Use a different control-flow.
- Sync-Python bodies (`backend="sync"`) **cannot be hard-killed** — that's a CPython limitation. `job_cancel` marks the Task cancelled (`j.cancelled=True`) but the thread keeps running until user code returns. Use `max_runtime` to bound wall-clock exposure; write cooperative loops that check for external stop signals if you can.

## Tool Discovery

When unsure which tools are available or what arguments they accept:

```python
help(read)        # docstring and signature
help(job_start)   # background jobs
help(shell)       # shell-command helper
dir()             # list everything in the namespace
```

## Coding Patterns

### Incremental Exploration

Explore step-by-step like a notebook — state carries over naturally:

```python
# Call 1 — survey
files = glob("src/**/*.py")
len(files)                        # → 47
```

```python
# Call 2 — drill in (files is still in memory)
contents = {f: read(f) for f in files}
large = {f: len(c) for f, c in contents.items() if len(c) > 5000}
large
```

```python
# Call 3 — act on what you found (contents is still in memory)
for f in large:
    edit(f, "deprecated_func", "new_func")
```

### Shell + Python

```python
log_job = job_start(shell("git log --oneline -20"))
job_wait(log_job.job_id)
log = "".join(e["chunk"] for e in log_job.progress if e["stream"] == "stdout")
fixes = [l for l in log.splitlines() if "fix" in l.lower()]
write("recent_fixes.txt", "\n".join(fixes))
```

### Error Handling in Loops

```python
results = []
for path in glob("docs/**/*.md"):
    try:
        content = read(path)
        results.append(f"{path}: {len(content)} chars")
    except Exception as e:
        results.append(f"{path}: ERROR {e}")
write("report.txt", "\n".join(results))
```

## Important Notes

- **Prefer anonymous**: let `python_exec(code=...)` auto-create an instance and reuse its echoed `instance_id`. Name instances only when you're running several in parallel.
- **Cell timeout**: `python_exec` caps each cell at 120s by default (configurable via `timeout=`). Hot loops and long-running commands should go in `job_*`.
- **Workspace boundary**: `read`, `write`, `edit`, `glob`, `ripgrep` are scoped to the workspace root. Paths outside the workspace are rejected.
- **Shell cwd**: `shell(...)` / the executor threads used by `job_start` run from the workspace/project root.
- **No imports needed**: registered tools are builtins. Standard library imports (`json`, `os.path`, `re`, etc.) work normally.
- **Async tools**: tools like `submit_checkpoint` and `subagent` are async-first. Both calling patterns work in `python_exec`:

  ```python
  # Both work — async tools have an automatic sync bridge
  result = submit_checkpoint("plan", "My Plan", "## Steps\n...")
  result = await submit_checkpoint("plan", "My Plan", "## Steps\n...")
  ```

- **Last expression**: the value of the last expression is returned as the result — useful for quick inspections without `print()`.

