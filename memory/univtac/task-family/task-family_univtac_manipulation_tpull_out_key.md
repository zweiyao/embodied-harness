---
id: task-family_univtac_manipulation_tpull_out_key
scope: task-family
suite: univtac
regime: manipulation
task_id: pull_out_key
task_language: 转动钥匙后从锁槽拔出
title: 拔出前比较双指可见区域
applies_when: 夹持钥匙转动后准备沿槽拔出，且两指有可比的光学深度观测
confidence: single-shot
evidence:
  cells:
    - univtac-qwen-target-tasks-20261203/revision2/boundary-screen/task2-seed33/boundary/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/boundary-screen/task2-seed33/v2/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/touch-screen/pair-02/task2-seed30/touch/attempt-01
    - univtac-qwen-target-tasks-20261203/baseline/task2-seed0/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/key-screen/task2-seed31/key/attempt-01
  attempts: 5
  outcome: pre_pull_footprint_hypothesis_unverified
---

# 拔出前比较双指可见区域

转动后准备拔出时，可用 `compare_tactile_footprint` 将准备好时的双指图与当前图比较。若两侧可见区域都缩小、移向边缘，先结合画面复核钥匙与夹爪的位置关系，再决定是否继续。背景变化、接触面被挡或两侧线索矛盾时保留不确定性。

单侧碰边或面积保持不能确认夹稳、转动阻力或拔出成功。转动阻力仍需独立的感知依据；控制器拒绝也不能作为阻力。来源中既有提前出现区域缩小的失败，也有区域保持的失败。该检查对新起始状态的收益待验证。

在启用接触动作检查的工作台，外拔前程序会自动比较初始与当前两侧光学接触区域。动作被拦截时，先复核钥匙与夹持面的相对运动和夹持状态。即使动作获准，仍需独立确认转动到位；面积稳定时也可能拔空，IK 拒绝也不能说明钥匙受阻。 程序对本任务成功率的收益待新局验证。
