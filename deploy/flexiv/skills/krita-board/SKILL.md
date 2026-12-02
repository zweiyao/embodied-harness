---
name: krita-board
description: >-
  Read Krita tablet/canvas status, set brushes, capture canvas PNGs, and export final artwork via the external studio API
  (http://10.162.159.30:8765). Activate when performing Flexiv pen/stylus drawing on the
  digital tablet connected to the Krita studio host.
---

# Krita 数位板自由绘画

通过同目录的 `./scripts/krita_board.py` 访问 Krita 工作台接口（默认 `http://10.162.159.30:8765`）。脚本直接继承当前网络环境，不要自行覆盖代理设置；机械臂运动仍只通过已注册的 RPent 控制工具执行。

## 1. 会话准备

1. **读取状态**：
   ```bash
   python3 "<skill_dir>/scripts/krita_board.py" status
   ```
   确认 `run.mode == "external"` 且 `pen.layout_ready == true`，记录 `run.id`（后续命令传 `--session-id <run.id>` 防止跨会话误操作）以及 `run.media.brushes` 允许的笔刷列表。
   - 若操作员尚未在网页启动外部控制且任务明确要求由程序启动，可先运行 `references` / `media` 查询 ID，再运行 `start --reference <id> --brushes <b1,b2> --paper <paper> --wait-ready`。
2. 用下方的 `canvas` 命令查看整张画布，依据参考图确定第一笔。

## 2. 直接绘画

根据笔尖与板面的实际观测，用 `move_eef` 将笔尖移至起笔位置，落笔、沿线行笔、抬笔。第一笔直接画参考图中的一段短线。按需在抬笔时换笔刷或笔宽：

```bash
python3 "<skill_dir>/scripts/krita_board.py" brush --session-id "<run.id>" --brush marker --size 12
```

## 3. 查看笔迹与完稿导出

1. 抬笔后读取完整画布：
   ```bash
   python3 "<skill_dir>/scripts/krita_board.py" canvas \
     --session-id "<run.id>" --out "$PWD/scratch/krita_canvas.png"
   ```
   用 `view_image` 对比落笔前后的画布。看到新增线条后，根据笔迹与参考图的差异决定下一笔。若画布没有留下笔迹，保持抬笔，报告实际观测。
2. **全部画完并抬笔后导出**（注意：`export` 会裁切去框并**关闭本次画布**，未全部确认画完前不要调用）：
   ```bash
   python3 "<skill_dir>/scripts/krita_board.py" export \
     --session-id "<run.id>" \
     --download-to "$PWD/scratch/krita_final.png"
   ```

## 4. 异常状态码处理

- `409`：当前会话、笔位（如未抬笔就换笔刷）或请求条件不符，先运行 `status` 核实真实状态，不要盲目重试。
- `408` / `504`：请求超时，先运行 `status` 检查会话和接触状态后再决定后续动作。
