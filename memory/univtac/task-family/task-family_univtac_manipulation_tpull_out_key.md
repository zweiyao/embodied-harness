---
id: task-family_univtac_manipulation_tpull_out_key
scope: task-family
suite: univtac
regime: manipulation
task_id: pull_out_key
task_language: 转动钥匙后从锁槽拔出
title: 拔出前区分旋转未到位与槽内阻力
applies_when: 已夹持槽内钥匙，在转动趋停时决定是否切换到拔出
confidence: single-shot
evidence:
  cells:
    - univtac-qwen-target-tasks-20261203/revision2/screen/task2-seed20/v2/attempt-01
    - univtac-qwen-target-tasks-20261203/astra/task2-seed10/attempt-01
  attempts: 2
  outcome: rotation_feedback_hypothesis_unverified
---

# 拔出前区分旋转未到位与槽内阻力

从转动切换到拔出前，用同一步的运动回执和实测姿态核对最后实际执行的目标。先看拒绝原因和已执行目标的 `orientation_error_rad`；一串目标只执行部分时，以最后实际执行的那个为准。逆解或连续性限制导致指令被拒，不能据此判定钥匙遇到阻力。

结合画面中钥匙相对槽口的转动与双指触觉变化，再决定是否沿槽口试拔。若目标未到位、钥匙被挡住或反馈来自不同步，阻力原因仍不确定。

来源中的失败局多次收到旋转拒绝后转为抬升；成功参考局也出现过到位误差。该判断对新起始状态的收益待验证。
