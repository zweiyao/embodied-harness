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
  attempts: 2
  outcome: one_native_success_one_failure_before_memory
---

# 对准后沿孔轴继续插入

管尖对准孔口后，只要管子仍沿孔轴进入，就继续往里插，尽量达到任务要求的插入深度。用管身相对孔口的运动核对进展；刚接触孔口、末端到位或画面静止，都不足以确认插入深度。若管身偏斜、沿孔轴不再前进或深度被遮挡，先核对对齐和进展，再决定是否继续推进。

来源中一局在深度被遮挡时以未确认状态结束，官方判定失败；另一局连续推进后由环境结束，官方判定成功。单独增加这条经验的收益尚未验证。
