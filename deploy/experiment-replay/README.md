# Offline experiment replay

Generate a standalone HTML replay from a completed RPent task directory. Use
the experiment environment's Python with Pillow installed.

```bash
python deploy/experiment-replay/export.py /path/to/task-run /path/to/task-run/replay.html
```

When the task directory is indexed by a workbench, **逐轮回放** opens this
file from its experiment card or detail page. For a run on the remote
simulation host, export there and copy the resulting HTML to the corresponding
local validation directory for offline viewing. Add `#turn-84` to either URL
to open entry 84.

API journals are ordered by model request and can show multiple tool calls
within a round. Codex SDK journals are ordered by their archived public
messages, tool activity and token-usage events. The SDK history exposes
activity entries and usage updates, so their indices identify replay entries.
Available model prompts, context-compaction events, tool returns, observations
and videos are drawn from the original archive. The exporter makes no model
requests. Events or assets absent from the archive have no replay entry.
