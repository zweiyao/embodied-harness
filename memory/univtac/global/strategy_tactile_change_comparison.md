---
id: strategy_tactile_change_comparison
scope: global
kind: strategy
title: 用动作反馈决定是否继续推进或转动
applies_when: UniVTAC 中已夹持物体接触孔口或槽口，遇到动作被拒、接触变化或物体进展不清
confidence: single-shot
evidence:
  cells:
    - univtac-qwen-target-tasks-20261203/astra/task1-seed10/attempt-01
    - univtac-qwen-target-tasks-20261203/astra/task1-seed11/attempt-01
    - univtac-qwen-target-tasks-20261203/astra/task2-seed10/attempt-01
    - univtac-qwen-target-tasks-20261203/candidate/task1-seed0/attempt-02
    - univtac-qwen-target-tasks-20261203/candidate/task2-seed0/attempt-01
  attempts: 5
  outcome: decision_timing_hypothesis_unverified
---

# 用动作反馈决定是否继续推进或转动

上一条指令未执行，或接触发生变化时，先核对实际执行反馈和物体相对孔口或槽口的运动。进展仍不清楚时，下一次 `move_eef` 只发一个目标，看过返回的观测再决定是否连续推进、转动或拔出。

插管和拔钥匙时，连续几次读取触觉可能得到重复标记，也可能换了一批标记。比较动作前后的接触变化时，可调用 `sensor_tactile_change_audit`，先看左右指的参考点和观测条件是否可比，再结合实测手部运动和画面中物体的运动解释变化。

一侧返回 unknown 时，保留该侧的不确定性。初始触觉可能已经有接触；标记位移无法直接给出阻力、滑移或任务完成结论。

Qwen 插管与拔钥匙的两条来源轨迹中都观察到了连续下发多个目标。第一版候选在两项任务各五局均未获官方成功。调整查看反馈的时机能否改变动作选择，仍待独立验证。
