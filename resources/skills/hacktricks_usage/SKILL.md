---
name: hacktricks_usage
description: Lightweight guidance for using the HackTricks index and tools
always: false
---
# HackTricks Usage

Use this skill when the task benefits from the local HackTricks corpus under `/root/hacktricks/src`.

## Workflow

1. Treat `prompt:hacktricks_kb` as an index only, not as the source material.
2. Use `hacktricks.search(...)` to find the most relevant file or section.
3. Use `hacktricks.read(...)` to pull only the needed snippet from the selected file.
4. Quote or summarize the specific file you inspected instead of paraphrasing the entire corpus.

## Rules

- Keep context small: read targeted snippets, not whole directories.
- Prefer citing the relative HackTricks path you actually opened.
- If the KB prompt is not bound for the current node, rely on `hacktricks.search(...)` first.
