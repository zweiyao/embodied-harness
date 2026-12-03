---
id: task-family_robodojo_manipulation_talign_blocks
scope: task-family
suite: robodojo
regime: manipulation
task_id: align_blocks
task_language: 用三角尺把三块积木推成一条对齐的直线，然后让机械臂回到初始位姿
title: 用三角尺推齐积木
applies_when: RoboDojo align_blocks 中尺子平放，可以沿桌面滑动
confidence: probable
evidence:
  cells:
    - 307746f73e4c6e3700fa
    - 852c36be46999fc75713
    - 7611f3c2ae2ad4a3746a
    - e53df1f017ad0457b5f1
  attempts: 4
  outcome: mixed
---

# 用三角尺推齐积木

先观察尺子可接触的一边、会碰到积木的一边，以及积木需要对齐的方向。让机械臂从可达的一侧接触尺子，沿桌面短推。每次观察尺子是否按预期平移，以及积木是否由尺子带动。

如果尺子旋转、卡住或偏离积木，重新观察并调整接触点、接近方向或手臂。判断是否推齐时，用同一桌面坐标系中的各块顶面中心估计行方向，再逐块比较它的一条直边与行方向。中心成行仍可能有单块斜放。顶面边缘模糊或被遮挡时换视角核对；仍有斜块时用尺子调整后重看。最后核对机械臂已回到起始位姿。

来源为实验 `307746f73e4c6e3700fa`。该局多次尝试夹尺未成功，随后直接用夹爪推积木，原生判定未成功。本批前两局用尺子推成一排后仍判失败，回放测量均发现单块偏转。第三局三块的边缘接近行方向，原生判定成功。新增核对方法能否提高成功率待配对验证。
