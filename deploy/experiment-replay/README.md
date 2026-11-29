# Offline experiment replay

Generate a standalone HTML replay from a completed RPent task directory. Use
the experiment environment's Python with Pillow installed.

```bash
python deploy/experiment-replay/export.py /path/to/task-run /path/to/replay.html
```

Open the HTML in a browser. Add `#turn-84` to the address to open entry 84.
Use a separate output file for each experiment. For a run on the remote
simulation host, export there and copy the resulting HTML to the corresponding
local validation directory.

API journals are ordered by model request and can show multiple tool calls
within a round. Codex SDK journals are ordered by their archived public
messages, tool activity and token-usage events. The SDK history exposes
activity entries and usage updates, so their indices identify replay entries.
Available model prompts, context-compaction events, tool returns, observations
and videos are drawn from the original archive. The exporter makes no model
requests. Events or assets absent from the archive have no replay entry.
