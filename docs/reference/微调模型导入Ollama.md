# 把微调后的 Qwen3.5 9B 导入本机 Ollama

本机 Windows 安装的是 Ollama 0.34.3。v0 采用路线甲，直接从已有 Q4_K_M 文件拆出独立投影。整个过程保留了微调后的权重和词表，无须下载合并后的 bf16 权重。原文件在该版 Ollama 加载时返回 HTTP 500，首个缺失张量为 `blk.0.ssm_beta.weight`。标准 GGUF 容器可以被识别，但推理引擎还需要识别其中的每一个模型张量。

独立 CPU 实例已加载两个新标签。24k 别名回答“中国的首都”得到“北京”，并返回了可解析的库存查询工具调用。v0 的五组输入在两个引擎上均逐字相同；同样条件下，官方基座为三组逐字相同。两处官方基座分叉的位置和实际输出见下表。

## v1 操作

在本机仓库根目录运行以下命令。输入应为相同 9B 基座、相同上游布局的单文件 Q4_K_M；选择新的模型名。要求 Python 3.11 或更高版本、Ollama 0.34.3 和本机现有的官方模型及 24k 参照别名。

```powershell
python .\ops\finetune\gguf_to_ollama.py <工作目录>\models\finetune\v1\model-Q4_K_M.gguf shenru-ft-v1-fixed
```

命令在输入旁生成 `model-Q4_K_M-ollama.gguf` 和 `.gguf.sha256`，并创建 `shenru-ft-v1-fixed:q4`、`shenru-ft-v1-fixed:9b-24k`。服务地址由 `--host`、`OLLAMA_HOST` 或默认本机地址决定。该命令只查看版本、回读配置及创建模型；本次实测显式指定 `--host 127.0.0.1:11500`。同名已有输出必须通过内容核对。再次运行会重新生成临时文件并比对哈希，因此目标目录需要额外约 5.7 GB 临时空间。正式训练件仍需用自己的输出复验。

## 两个文件的布局

形状均采用 GGUF 的顺序，最快变化的维度写在前面。32 层中的第 3、7、11、15、19、23、27、31 层使用全注意力，其余 24 层使用线性注意力。表中省略了层前缀 `blk.N.`。

| 上游 v0 | 官方文本模型 | 改写动作与量化类型 |
| --- | --- | --- |
| `attn_qkv_gate.weight`，4096×12288 | `attn_qkv.weight`，4096×8192；`attn_gate.weight`，4096×4096 | 前 8192 行为 QKV，后 4096 行为门控 Z。各层原有的 Q4_K 或 Q6_K 同时保留给两部分 |
| `ssm_beta_alpha.weight`，4096×64 | `ssm_beta.weight` 与 `ssm_alpha.weight`，各 4096×32 | 前 32 行为 β，后 32 行为 α，均为 Q4_K |
| 其余 331 个张量 | 同名、同形状、同量化类型 | 原样复制，包括全部卷积、A、dt、SSM 输出投影、全注意力、FFN、输入输出嵌入及归一化权重 |

上游 379 个张量变为官方所需的 427 个。对应后的形状全部一致。改写件有 12 个门控张量为 Q6_K，官方对应张量为 Q4_K，层号为 0、1、2、6、9、12、18、21、24、28、29、30。合并量化时，上游按 QKV 决定整块类型，Q4_K_M 会为部分层选用 Q6_K；拆开后维持原精度才能保留原权重。其余 415 个类型与官方完全相同。[上游量化分类](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/src/llama-quant.cpp#L123-L133) · [逐层混合精度选择](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/src/llama-quant.cpp#L651-L680) · [427 项完整对照](微调模型导入证据/逐张量对照.csv)

### 为什么按行拆就够了

v0 的上游提交为 `7d9b931df9bb7c689f067a7fed23e7f5253951f6`。该版本先完成 V 头重排，然后在 HF 矩阵的输出行维度调用 `torch.cat(..., dim=0)`，拼接次序分别为 QKV、Z 和 β、α。每行有 4096 个输入元素，恰好是 16 个 256 元素的 K 量化块。脚本只改张量描述、数据偏移和对齐填充，用 4 MiB 分块拷贝每个原始字节。[上游拼接实现](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/conversion/qwen.py#L503-L526) · [两组拼接的次序](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/conversion/qwen.py#L733-L742) · [上游运行时的两种布局](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/src/models/qwen35.cpp)

Ollama 此标签固定使用 llama.cpp **b10969**，构建时读取版本并拉取对应源码。其 Qwen3.5 加载器逐个创建 β、α，并分别使用 QKV 和 Z。这里 K 有 16 头，每头 128 维；V 有 32 头，每头 128 维。QKV 输出行数为 2×16×128＋32×128＝8192。两个版本的转换器都已经把 V 头的组索引和组内索引互换；再交换一次会改变语义。两个实际模型所有 24 层的 `ssm_a`、`ssm_dt.bias`、`ssm_conv1d.weight` 均已逐字节核对相同。两份文件也均未触发 Ollama 针对另一种旧发布格式的专用探测条件。[Ollama 固定版本](https://github.com/ollama/ollama/blob/v0.34.3/LLAMA_CPP_VERSION) · [固定版本的加载器](https://github.com/ggml-org/llama.cpp/blob/391fac16460f15233a7740550d858ac96df3419d/src/models/qwen35.cpp#L54-L85) · [旧版分头重排](https://github.com/ggml-org/llama.cpp/blob/391fac16460f15233a7740550d858ac96df3419d/conversion/qwen.py#L569-L618) · [新版分头重排](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/conversion/qwen.py#L662-L716) · [Ollama 兼容层](https://github.com/ollama/ollama/blob/v0.34.3/llama/compat/llama-ollama-compat.cpp#L926-L950)

### 元数据、词表与模板

| 范围 | 实测结果 | 处理 |
| --- | --- | --- |
| 共同键 | 共 34 个，其中 33 个的序列化值逐字节相同。唯一差异是 `general.name`，上游为 `Merged`，官方为 `Source` | 保留微调件原值 |
| 仅官方有的 7 个键 | `general.base_model.count` 及第 0 个基座的 `name`、`organization`、`repo_url`，另有 `general.license`、`general.license.link`、`general.tags`。标签为 `image-text-to-text` | 这些是模型卡的来源说明。未将官方文件的身份描述写入微调件；Ollama 模型另保留官方许可层 |
| 仅上游有的 3 个键 | `tokenizer.ggml.add_eos_token=false`、`tokenizer.ggml.clean_spaces=false`、`tokenizer.ggml.normalizer.nfc=true` | 保留显式的分词配置 |
| 架构与分词 | 全部 `qwen35.*`、词表、合并规则、token 类型、EOS 248046、padding 248044、GGUF 内的聊天模板相同 | 推理所需元数据无须补键。所有 37 个输入键都原样保留 |

上游读取模型卡和 HF 分词文件后按可用字段写出元数据。清单能证明两个产物实际包含的字段；官方 blob 的完整生成命令没有随文件提供。长数组与模板在清单中以原始 GGUF 值（含类型标签）的字节数和 SHA-256 表示。[模型卡读取与写出](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/gguf-py/gguf/metadata.py) · [分词元数据写出](https://github.com/ggml-org/llama.cpp/blob/7d9b931df9bb7c689f067a7fed23e7f5253951f6/gguf-py/gguf/vocab.py) · [上游清单](微调模型导入证据/上游清单.json) · [官方清单](微调模型导入证据/官方清单.json) · [逐键对照](微调模型导入证据/逐键对照.csv)

## 模型与文件

| 项目 | 结果 |
| --- | --- |
| 上游文本 GGUF | 5,681,010,560 字节。SHA-256 `56de038daf31d462b1a7eb9e68e316c5a497f2a14d16ab3978bde634838c241b`，与交付清单吻合 |
| 官方文本层 | 5,629,109,120 字节。清单摘要 `02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d`，由本机 `qwen3.5:9b-q4_K_M` 清单定位 |
| 改写件 | `<工作目录>\models\finetune\v0\model-Q4_K_M-ollama.gguf`，5,681,013,312 字节。SHA-256 `cd2262a11da8c96eb1facd9c4ea3d0ccb7c6b7b33a113de7667b5fc582aae434` |
| 有效权重回读 | 全部 427 项分别与原文件对应区间比较，5,670,045,696 字节全部相同；文件总长的增量为张量描述和对齐开销 |
| `shenru-ft-v0-fixed:q4` | 复用官方视觉投影仪、`TEMPLATE {{ .Prompt }}`、`RENDERER qwen3.5`、`PARSER qwen3.5` 及采样参数。官方未显式设置 `PARAMETER stop` |
| `shenru-ft-v0-fixed:9b-24k` | 复用本机 `shenru-nexent-qwen35:9b-24k` 的模板与参数，含上下文 24576、温度 0、批大小 64、推理线程 4 |

## 实际推理结果

两个引擎串行运行。上游使用独立评测任务已下载的官方 Windows CPU 包 b12651；转换 v0 的提交和运行对照的二进制版本分别记录。上游用 `--device none -ngl 0`，Ollama 用 CPU 专用目录启动 0.34.3，目录只含原安装的可执行文件和 CPU 库。推理端口分别为 11501 和 11500。Ollama 的原始生成请求设置 `raw=true, think=false, logprobs=true`，上游使用 `/completion` 和 `n_probs=1`；两边发送相同的 UTF-8 ChatML，助手起始位置带关闭思考的前缀。采样温度为 0，top_k 为 1，重复惩罚为 1，存在与频率惩罚均为 0。上下文 2048，线程 4，批大小 64，生成上限 256；十个配对结果均自然停止。[上游 CPU 发行包](https://github.com/ggml-org/llama.cpp/releases/tag/b12651)

| 自拟输入 | 输入 token 数（两边一致） | 微调 v0：上游与 Ollama 的共同输出 | 官方基座：两引擎对照 |
| --- | ---: | --- | --- |
| 压缩工作原则 | 52 | 核实后下结论 | 逐字相同，均为“先核后结” |
| 乘法算式 | 56 | `37×28=1036` | 逐字相同 |
| 解释接口验收 | 56 | 接口200仅表示请求成功，不代表业务验收完成。 | 第 **14** 个正文 token 分叉。上游结尾为“已验证通过。”，Ollama 为“已完全验证。” |
| 固定 JSON | 54 | `{"结论":"可比对","风险":"模板差异"}` | 逐字相同 |
| 读取长工具返回，报告最低库存 | 828 | 最低库存：CN-013，15件。 | 第 **12** 个正文 token 分叉。上游写“15件”，Ollama 写“15 件” |

长输入含前一轮助手发起的工具调用、18 条库存记录和后续追问。每组同时比对整段输出及 API 实际返回的逐 token 字节，从 1 开始计数。上游额外返回一个无正文的 EOS 248046。Ollama 用独立的结束原因表示停止，因此正文比较单列 EOS。官方参照使用同一个官方文本 blob；它也能在上游加载。同一权重在两版引擎上可能出现采样分叉，五条结果的外推范围仅限本次配置与输入。[完整原始输入、逐条输出及 token 字节](微调模型导入证据/跨引擎输出.json)

在 24k 别名上另发原生 `/api/chat` 请求，均设置 `think=false`。普通问答得到“北京”。给出库存查询的函数定义后，响应包含 `message.tool_calls[0].function.name = "query_inventory"` 和参数对象 `{"warehouse":"华东一号仓"}`。此项检查了函数名与参数，未执行外部库存查询。运行中 `/api/ps` 回读确认该别名实际分配了 24576 上下文；这里没有声称填满 24576 个输入 token。[原生问答及工具调用](微调模型导入证据/聊天和工具.json)

三个 Ollama 驻留记录的 `size_vram` 均为 0。启动前和结束后的全机显存分别为 10513、10517 MiB，运行中因另有任务而波动，独立服务及推理子进程均未出现在同期 NVIDIA 进程清单中。对照期间每 3 秒采样，服务与推理进程工作集合计最高 8452.8 MiB，私有提交合计最高 7824.6 MiB。结束后两个验证端口均无监听。常驻 11434 只做标签列表回读，两个新名字均已可见。[运行和关闭记录](微调模型导入证据/运行记录.json)

## 其他导入路线与适用边界

Ollama 官方导入文档支持以 `FROM` 指向 GGUF 文件或 safetensors 目录。v0.34.3 已经使用 `create/` 处理 safetensors，Qwen3.5 的导入策略在 `create/qwen35.go`。这种导入保留 safetensors 格式，调度到 MLX；能否运行取决于平台上可加载的 MLX 运行库。当前使用的是 Windows 上的 llama.cpp GGUF 路径。v0.34.3 的命令行和服务端均明确拒绝新建 `ADAPTER`，因此 160 MB 的 LoRA 包无法单独完成此导入。路线甲已经得到可用文件，未下载 bf16 权重，未启动路线丙的显卡服务。[官方导入文档](https://docs.ollama.com/import) · [此版本的 Qwen3.5 转换代码](https://github.com/ollama/ollama/blob/v0.34.3/create/qwen35.go) · [safetensors 清单](https://github.com/ollama/ollama/blob/v0.34.3/create/manifest.go#L54-L74) · [运行时路由](https://github.com/ollama/ollama/blob/v0.34.3/server/sched.go#L528-L594) · [ADAPTER 命令行限制](https://github.com/ollama/ollama/blob/v0.34.3/cmd/cmd.go#L292-L336) · [服务端限制](https://github.com/ollama/ollama/blob/v0.34.3/server/create.go#L78-L88)

只验证了单文件、稠密 Qwen3.5 9B、上述转换器、Q4_K_M 和 Ollama 0.34.3。新版本的投影命名、分头顺序、模型结构、分词器或模板若有变化，应先重新核对源码和清单。脚本按参照文件核验架构元数据、输出张量名和形状；相同形状本身不能证明未来转换器仍使用相同排列。本次验收只覆盖文本和工具调用。

## 仓库测试

最终代码运行 pytest 得到 **367 项通过、3 项未选中**。新增的三项测试用合成量化块验证拆分顺序、偏移、对齐和字节保真，并覆盖非法形状、重复导入的配置核对和标签处理。两项 OCR 测试由仓库默认配置排除。第三项 `tests/test_finetune_prep.py::test_every_evaluation_row_is_blocked` 会逐题读取真实 `data/eval/`；本次遵守禁读要求，未执行该项，也未用替代数据模拟通过。v1 权重尚未实测。
