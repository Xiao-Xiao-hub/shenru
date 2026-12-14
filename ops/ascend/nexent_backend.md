# 在 Nexent 登记昇腾对话模型

以下操作面向已经部署“慎入”的 Nexent v2.8.5 租户。对话推理服务、平台知识库的向量模型和 MCP 工具服务各有自己的地址。切换对话模型时，向量检索继续使用原来登记的向量模型。

## 在界面登记

1. 从运行 Nexent 的容器访问模型基址下的 `/models`，核对返回的 `data[].id`。ModelArts 910B 示例使用宿主机转发端口 `18457`。转发方法与容器内检查命令见 [ModelArts 操作手册](modelarts_notebook.md#4-接到-mac-和-nexent)。
2. 打开“模型管理”，新增对话模型，供应方选 `OpenAI-API-Compatible`。按下表填写，服务启用 API 鉴权时使用该服务的凭据。Notebook 的网页登录凭据只用于云平台入口。
3. 在模型的自定义参数中添加 `chat_template_kwargs`，类型为 JSON 对象，值为 `{"enable_thinking":false}`。通过配置 API 提交时，外层结构为 `{"extra_params":{"__custom__":{"chat_template_kwargs":{"enable_thinking":false}}}}`。关闭思考后，生成预算可用于最终正文。
4. 执行模型健康检查并保存。在智能体编排中选择该对话模型，将单次输出上限设为 4096，温度设为 0。若智能体设置了按模型覆盖的参数，在新模型 ID 下同样填写上一步的自定义参数。保存并发布，打开新会话，问一道需要 `regulation_lookup` 的法规题，从工具记录核对工具名、参数、返回依据和最终正文。希望保留本地入口时，在智能体副本上完成绑定。

| 参数 | 910B / ModelArts 示例 | Atlas 300I Duo 文档配置 |
|---|---|---|
| 模型基址 | `http://host.docker.internal:18457/v1` | 从容器可达的 310P 服务基址，含 `/v1` |
| 模型名 | `ascend-qwen35-9b` | `qwen3.5` |
| 服务端上下文 / 单次输出 / 最大输入 | 24576 / 4096 / 20480 | 16384 / 4096 / 12288 |
| 工具调用 | 服务启动带 `--enable-auto-tool-choice --tool-call-parser qwen3_coder`，思考解析器为 `qwen3` | 同一模型采用相同解析器，此组合未在 Duo 上实测 |

更改脚本的 `SERVED_MODEL_NAME` 后，登记时使用新的名字。地址填到 `/v1` 一级，Nexent 自行拼接聊天路径。输出预算在上下文内预留。[910B 实测](../../docs/reference/昇腾真机推理实测.md) · [300I Duo 启动脚本](serve_vllm_ascend_300i.sh)

## 一条命令登记并探测

在可访问 Nexent 配置 API 的机器上进入仓库根目录，先执行 `uv sync --extra dev --extra nexent`。使用原 Nexent 部署在仓库外的环境文件，里面须有现有平台管理员的 `NEXENT_SUPER_ADMIN_EMAIL` 和 `NEXENT_SUPER_ADMIN_PASSWORD`，以及该部署使用的租户账户与配置服务地址。下例假设该文件在 `$HOME/.config/shenru/nexent.env`。部署启用鉴权时，模型 API 密钥通过环境变量 `SHENRU_LLM_API_KEY` 或该文件提供。

```bash
SHENRU_LLM_BACKEND=vllm SHENRU_LLM_BASE_URL=http://host.docker.internal:18457/v1 \
SHENRU_LLM_MODEL=ascend-qwen35-9b SHENRU_REASONING_EFFORT=none \
uv run python ops/nexent/setup.py --env-file "$HOME/.config/shenru/nexent.env" --only models
```

命令按“慎入 vllm 对话”这个显示名创建或更新模型，验证连通性并保存为平台默认对话模型。显式写 `none` 可覆盖旧 Ollama 环境文件中保存的 `low`。已有智能体独立保存模型 ID 和参数，仍需按第 4 步绑定、发布。也可对已配好知识库、MCP 和技能的部署，用相同环境将上面命令最后的 `--only models` 换为 `--only agent`，由脚本更新主智能体 `shenru`，配置有变化时发布新版本。该命令操作主智能体；为副本接入请使用界面。

300I Duo 将 `SHENRU_NUM_CTX` 设为 `16384`，模型名与地址换成表中对应值。910B 脚本与 Nexent 默认上下文同为 24576，默认输出上限 `SHENRU_OUTPUT_TOKENS=4096`。批量作答脚本只提交问题给已发布的智能体，使用副本时通过 `--agent-id` 指定它。[配置脚本](../nexent/setup.py) · [批量作答脚本](../nexent/e5_batch.py)
