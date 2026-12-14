---
name: confined-space-knowledge-update
description: |
  处理对知识图谱的纠错和更新：用户指出某条规定、阈值或案例信息有误，或者有新法规、新事故要纳入时，
  生成待确认的变更，经用户明确同意后应用，并说明哪些既有核查结论因此改变、哪些不受影响。
tags:
  - confined-space
  - knowledge-graph
  - feedback
---
# 知识更新与反馈

## 原则

改动分两步：**先提出、后确认**。提出的变更不影响任何结论；用户明确说“确认生效”之后才能调用 `update_apply`。

## 做法：用户认为某个数值或规定应该改（两步）

第 1 步，找到要改的节点编号（改数值界限时加 `types="Threshold"`；注意选单位相同的那一个，如 ppm）：

<code>
print(kg_search(query="硫化氢 报警值", types="Threshold"))
</code>

第 2 步，提交纠错或企业内部设定建议。`correction_json` 只写要改的部分；它会直接返回“影响预览”并绑定当前基准图谱版本，不需要再调用 `update_preview`：

<code>
print(feedback_submit(target="上一步找到的编号", correction_json='{"props": {"enterprise_value": 5}}', by="用户", note="企业内部从严设置报警值"))
</code>

然后直接作答：照返回的“答复草稿”写（变更集编号、现在的值和建议的值、要重算多少条、哪些结论会变、哪些不受影响；说明它还没有生效，等用户确认）。数字以草稿为准，不要自己数。

注意区分节点类型：
- **法定阈值节点（`Threshold`）**：企业反馈只能设置**不宽于国家标准的企业报警设定值**（`{"props": {"enterprise_value": 5}}`），法定准入底线保持不变；试图放宽法定底线、停用法定阈值或改其有效期会被服务端拒绝（标准修订须凭正式修改单办理）。
- **其他候选或案例节点**：可改属性、有效期 `{"valid_to": "2027-01-01"}` 或将错误候选标为 `{"status": "rejected"}`。

## 用户明确说“确认生效”之后

<code>
print(update_apply(change_set_id="变更集编号", reviewer="用户"))
</code>

按返回内容说明：图谱从第几版升到第几版、哪些结论重算了、哪些结论变了、多少条没受影响。若预览后图谱已被其他变更升版，`update_apply` 会提示版本不匹配，须重新预览后再确认。

## 必须遵守

- 没有用户的明确同意，不调用 `update_apply`。
- 默认会话绑定 `kg_search`、`cite`、`feedback_submit`、`update_apply`；查看全部待办、单独重新预览、驳回待定变更等操作在查看端网页（`/changes`）或增配全工具模式（`SHENRU_AGENT_TOOLS=all`）下使用，详见 `reference.md`。
