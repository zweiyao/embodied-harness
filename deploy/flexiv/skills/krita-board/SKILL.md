---
name: krita-board
description: >-
  Read Krita tablet/canvas status, establish ROI selection, set brushes, verify pen-down
  coordinates, capture canvas/ROI PNGs, and export final artwork via the external studio API
  (http://10.162.159.30:8765). Activate when performing Flexiv pen/stylus drawing on the
  digital tablet connected to the Krita studio host.
---

# Krita 数位板外部观测与逐笔校验

通过同目录的 `./scripts/krita_board.py` 访问 Krita 工作台接口（默认 `http://10.162.159.30:8765`）。脚本直接继承当前网络环境，不要自行覆盖代理设置；机械臂运动仍只通过已注册的 RPent 控制工具执行。

## 1. 会话准备与一次定位

1. **读取状态**：
   ```bash
   python3 "<skill_dir>/scripts/krita_board.py" status
   ```
   确认 `run.mode == "external"` 且 `pen.layout_ready == true`，记录 `run.id`（后续命令传 `--session-id <run.id>` 防止跨会话误操作）以及 `run.media.brushes` 允许的笔刷列表。
   - 若操作员尚未在网页启动外部控制且任务明确要求由程序启动，可先运行 `references` / `media` 查询 ID，再运行 `start --reference <id> --brushes <b1,b2> --paper <paper> --wait-ready`。
2. **轻点探测并建立选区（仅首轮一次）**：
   - 若 `pen.roi` 为空且 `pen.phase == "waiting_probe"`：操作机械臂使笔尖在数位板可达区域轻触一次并抬笔，再次运行 `status` 确认 `pen.phase == "probe_ready"`。
   - 建立选区：
     ```bash
     python3 "<skill_dir>/scripts/krita_board.py" setup-selection --session-id "<run.id>"
     ```
   - 记录返回的 `roi: [x, y, w, h]` 与顺时针四角 `corners`（左上起）。母画布左上角为 `(0, 0)`，向右 `+x`、向下 `+y`（单位：母画布像素）。参考图内像素 `(u, v)` 换算为母画布目标坐标：`target_x = x + u`，`target_y = y + v`。始终以返回的实际 `roi` 为准。

## 2. 换笔刷、逐笔起笔校验与笔尖闭环修正

1. **抬笔状态下切换笔刷/笔宽**（`0.65`–`90` px，仅限当前会话已启用笔刷）：
   ```bash
   python3 "<skill_dir>/scripts/krita_board.py" brush --session-id "<run.id>" --brush marker --size 12
   ```
2. **落笔起点校验（`verify-point`）**：
   - 将笔尖移至预期起点上方并落笔接触板面，**保持静止**。
   - 先运行 `status` 确认 `pen.contact == true` 并读取新的 `pen.contact_id`。
   - 调用校验：
     ```bash
     python3 "<skill_dir>/scripts/krita_board.py" verify-point \
       --session-id "<run.id>" --target-x 420 --target-y 310 --tolerance 3 --contact-id 2
     ```
3. **按校验结果调整笔尖动作**：
   - **`ok: true`（且当前仍处于 `pen.contact == true`）**：保持压笔状态执行当前笔画轨迹；收笔抬起后调用 `status` 读取 `pen.last_lift` 核对实测终点坐标，并结合起点 `actual` 与终点 `last_lift` 更新局部「母画布像素 ↔ 机械臂基座 TCP」映射关系。
   - **`ok: false`（起笔超差）**：**禁止直接行笔，立即抬笔离开板面**！
     - 返回的 `dx, dy` 定义为 `actual - target`（实测减目标，母画布像素）。
     - 若返回 `undo == "pending_lift"`，抬笔后轮询 `status` **必须等到 `pen.phase == "retry"`**（此时 Krita 已自动撤销错点，`pen.last_undo` 为 `undone` 或 `no_pixel_change`），再按 `(-dx, -dy)` 对应的板面物理偏移修正机械臂落点，重新落笔并校验。

## 3. 查看画布画面与完稿导出

1. **读取母画布与选区局部图**：
   ```bash
   python3 "<skill_dir>/scripts/krita_board.py" canvas \
     --session-id "<run.id>" \
     --out "$PWD/scratch/krita_canvas.png" \
     --crop-roi "$PWD/scratch/krita_roi.png"
   ```
   随后用 `view_image` 查看 `scratch/krita_roi.png`（或完整画布），对照参考图检查线条位置、粗细、断笔或漏画，决定下一笔或补笔。
2. **全部画完并抬笔后导出**（注意：`export` 会裁切去框并**关闭本次画布**，未全部确认画完前不要调用）：
   ```bash
   python3 "<skill_dir>/scripts/krita_board.py" export \
     --session-id "<run.id>" \
     --download-to "$PWD/scratch/krita_final.png"
   ```

## 4. 异常状态码处理

- `409`：当前会话、笔位（如未抬笔就换笔刷、未在 `probe_ready` 就建选区）或阶段不符，先运行 `status` 核实真实状态，不要盲目重试。
- `408` / `504`：请求超时，先运行 `status` 检查接触状态与阶段后再决定后续动作。
