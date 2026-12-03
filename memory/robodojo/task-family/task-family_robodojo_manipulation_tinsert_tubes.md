---
id: task-family_robodojo_manipulation_tinsert_tubes
scope: task-family
suite: robodojo
regime: manipulation
task_id: insert_tubes
task_language: 将管子逐支插入架子
title: 从管帽测量持管倾斜
applies_when: 管帽端面平坦、和管轴垂直，腕部能看清该端面且有有效深度
confidence: single-shot
evidence:
  cells:
    - cd1ef68b3fbc87e20338
  attempts: 1
  outcome: native_success
---

# 从管帽测量持管倾斜

抓取后，管轴与腕姿的关系可能每支都不同。从同一平坦管帽上取分散且不共线的深度点，用这些点拟合平面，以法线估计管轴。比较管轴与目标孔轴，调整腕姿后再采样核对。若混入背景、端面被遮挡或点接近一条直线，换视角重新测量。管轴对准后，还要分别核对管尖位置与松爪后的支撑。

来源局三支管均在调整后复测，随后逐支放入，原生判定成功。这是一次成功示例，经验在其他布局的效果待验证。
