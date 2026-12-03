---
id: strategy_loaded_transfer
scope: global
kind: strategy
title: 搬运时保持物体与夹爪的相对姿态
applies_when: RoboDojo 中物体已被夹持，搬运过程要求物体保持朝向或容易滑脱
confidence: probable
evidence:
  cells:
    - 046cce00d035f857878e
    - f27c2833a1e0ee76f9f6
    - 6437b24aabc823025f5f
    - 92446abc2f94ef960dbb
  attempts: 4
---

# 搬运时保持物体与夹爪的相对姿态

空手且路径通畅时可用 move_to。持物时先判断转腕是否会翻转物体或使接触松脱。move_to 只指定目标位置，即使显式闭爪也可能换腕姿。需要保持朝向时，用 move_eef 沿用抓取臂实测的四元数并保持闭爪，再根据腕部和外部画面决定下一段。若指间物体已滑出或翻转，先重新定位它。

叠碗的归档中，位置到达后曾掉碗，重抓后分段保持腕姿完成了搬运；另一次碗翻转后仍被当作有效底碗。遮盖和投瓶中也出现了脱离。观察支持该风险；这条经验能否提高整局成功率待配对验证。
