---
id: task-family_univtac_manipulation_tpull_out_key
scope: task-family
suite: univtac
regime: manipulation
task_id: pull_out_key
task_language: 转动钥匙后从锁槽拔出
title: 首次沿槽拔出后核对钥匙运动
applies_when: 已在转动中感到机械阻力，准备首次沿槽拔出钥匙
confidence: single-shot
evidence:
  cells:
    - univtac-qwen-target-tasks-20261203/astra/task2-seed10/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/depth-screen/task2-seed30/depth/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/touch-screen/pair-01/task2-seed30/touch/attempt-01
  attempts: 3
  outcome: first_axial_feedback_hypothesis_unverified
---

# 首次沿槽拔出后核对钥匙运动

转动中已感到机械阻力、准备沿槽拔出时，首次只提交一个便于停下核对的短程目标。用返回的画面和触觉检查钥匙是否相对静止槽口移动，再决定是否继续拔出。钥匙被遮挡或只有手部位姿变化时，保留对钥匙进展的不确定性。

阻力尚不明确时继续核对感知依据。逆解拒绝、累计转角和动作次数都不能确认机械阻力。

来源中既有分次拔出的成功局，也有一次拔出即成功的局。该经验用于在首次拔出后留下观察机会；对成功率及效率的影响待验证。
