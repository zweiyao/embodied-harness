---
id: strategy_stationary_gripper_close
scope: global
kind: strategy
title: 闭爪前先停稳抓取臂
applies_when: 抓取静止目标，抓取侧机械臂已对准目标并准备闭爪
confidence: single-shot
evidence:
  cells:
    - cd1ef68b3fbc87e20338
  attempts: 1
---

# 闭爪前先停稳抓取臂

关闭夹爪前，先让抓取侧机械臂停在已对准的抓取位姿。若仍在移动或转腕，先完成对准；闭爪时沿用当前实测的末端位置和朝向。

来源局的审计记录了三次在固定抓取位姿闭爪，整局插管成功。这条经验对成功率的独立贡献尚未验证。
