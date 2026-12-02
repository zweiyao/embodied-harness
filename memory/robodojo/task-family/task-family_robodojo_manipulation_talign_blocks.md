---
id: task-family_robodojo_manipulation_talign_blocks
scope: task-family
suite: robodojo
regime: manipulation
task_id: align_blocks
task_language: 用三角尺把三块积木推成一条对齐的直线，然后让机械臂回到初始位姿
title: 用三角尺推齐积木
applies_when: RoboDojo align_blocks 中尺子平放，可以沿桌面滑动
confidence: single-shot
evidence:
  cells:
    - 307746f73e4c6e3700fa
  attempts: 1
  outcome: native_failure
---

# 用三角尺推齐积木

先观察尺子可接触的一边、会碰到积木的一边，以及积木需要对齐的方向。让机械臂从可达的一侧接触尺子，沿桌面短推。每次观察尺子是否按预期平移，以及积木是否由尺子带动。

如果尺子旋转、卡住或偏离积木，重新观察并调整接触点、接近方向或手臂。任务完成时核对积木成排、推力由尺子传递、机械臂已回到起始位姿。

来源为实验 `307746f73e4c6e3700fa`。该局多次尝试夹尺未成功，随后直接用夹爪推积木，原生判定未成功。桌面推尺策略尚待仿真验证。
