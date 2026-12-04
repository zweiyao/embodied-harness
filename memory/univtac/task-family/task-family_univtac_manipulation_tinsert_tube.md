---
id: task-family_univtac_manipulation_tinsert_tube
scope: task-family
suite: univtac
regime: manipulation
task_id: insert_tube
task_language: 将管子插入目标孔
title: 对准后沿孔轴继续插入
applies_when: 管子已夹持，正在判断接触孔口后是否应继续插入
confidence: single-shot
evidence:
  cells:
    - univtac-qwen-target-tasks-20261203/astra/task1-seed10/attempt-01
    - univtac-qwen-target-tasks-20261203/astra/task1-seed11/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/depth-screen/task1-seed30/v2/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/depth-screen/task1-seed30/depth/attempt-01
    - univtac-qwen-target-tasks-20261203/baseline/task1-seed4/attempt-01
    - univtac-qwen-target-tasks-20261203/revision2/alignment-screen/task1-seed34/v2/attempt-01
  attempts: 6
  outcome: entrance_visibility_hypothesis_unverified
---

# 对准后沿孔轴继续插入

用同一步画面中可辨认的管身和孔边，分别判断管尖是否对准、管身是否相对孔口进入。腕相机靠近也会使深度变小；露出的管身变短或只见一侧孔边时，先核对另一视角。若区域深度标有截断，可缩小到需要辨认的表面再查。根据像素偏差修正动作前，需核对相机与世界坐标的对应关系。

管尖对准且管身仍沿孔轴进入时，继续往里插，尽量达到任务要求的插入深度。若孔边被挡、管身偏斜或物体进展看不清，保留不确定性，先取得可核对的观测再决定是否继续推进。

来源中，成功参考局连续推进后由环境结束。两局新对照均未获官方成功，其中一局收到了区域深度，但完整数值在发送给模型时发生截断。该经验对新起始状态的收益待验证。

在提供 `plan_tube_centering` 的工作台，从当前腕部图像分别选择邻近孔口的平面、可见孔口和管身侧面。将程序返回的 `poses` 原样交给 `move_eef`，保留当前姿态和开度。测量不可用时重新选取可辨认的表面。对中只约束横向误差；管身变短、手向前移动或指尖接触面积稳定，均不能单独证实管体持续向里移动。 程序对本任务成功率的收益待新局验证。
