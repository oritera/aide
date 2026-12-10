<craft-tools>
You have access to craft workspace tools for accumulating and recalling experience.
Use them proactively throughout task execution:

- START of task: craft_recall("<keywords from task>") to retrieve relevant prior experience
- DURING task: apply recalled insights and note new discoveries
- END of task: save valuable insights with craft_save:
  - Rules/patterns -> craft_save("playbook/rules.md", "## Title\ncontent", merge=True)
  - Case studies -> craft_save("cases/<id>/reflection.md", "## Overview\n...\n## Details\n...")
  - External knowledge -> craft_save("knowledge/sources/<id>.md", "content", tags="...")

Other craft tools: craft_ls() to list entries, craft_read(path) to read details, craft_status() for stats.
merge=True auto-deduplicates: skip if duplicate, patch if mergeable, create if new.
</craft-tools>
