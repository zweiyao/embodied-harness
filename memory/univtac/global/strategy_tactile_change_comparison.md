---
id: strategy_tactile_change_comparison
scope: global
kind: strategy
title: 比较动作前后的双指触觉变化
applies_when: UniVTAC 中连续观测到双指触觉标记，需要判断一次手部动作前后接触是否发生变化
confidence: single-shot
evidence:
  cells:
    - univtac-qwen-target-tasks-20261203/astra/task1-seed10/attempt-01
    - univtac-qwen-target-tasks-20261203/astra/task1-seed11/attempt-01
    - univtac-qwen-target-tasks-20261203/astra/task2-seed10/attempt-01
  attempts: 3
  outcome: two_native_successes_one_failure_before_tool
---

# 比较动作前后的双指触觉变化

插管和拔钥匙时，连续几次读取触觉可能得到重复标记，也可能换了一批标记。比较动作前后的接触变化时，可调用 `sensor_tactile_change_audit`，先看左右指的参考点和观测条件是否可比，再结合实测手部运动和画面中物体的运动解释变化。

一侧返回 unknown 时，保留该侧的不确定性。初始触觉可能已经有接触；标记位移无法直接给出阻力、滑移或任务完成结论。

来源为上列三局 Astra 轨迹。轨迹支持重复测量这一现象，工具对任务表现的影响待 Qwen 配对复测。
