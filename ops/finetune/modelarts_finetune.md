# 在 ModelArts 单卡上做第一次 LoRA 微调

正式数据在 `data/finetune/v1/`。先看 stats.json 的成品对话数、长度和实际通过率。先前的小样保存在 pilot/，用于复核流水线改进过程。本次在 Mac 制数、核对数据和预览训练配置。本工作区的训练和导出脚本只做配置预览。另一个工作包已在同规格卡上实际完成 2k、4k、8k 的 50 步冒烟，参数和记录见[昇腾微调冒烟测试](../../docs/reference/昇腾微调冒烟测试.md)。本批 2,084 条的全量训练、合并、量化与部署效果仍待验证。[准备报告](../../docs/reference/微调准备.md) · [相同机型的推理实测](../../docs/reference/昇腾真机推理实测.md)

## 1. 在 Mac 复核训练数据

`train.swift.jsonl`、`val.swift.jsonl` 是 ms-swift 对话；`train.factory.jsonl`、`val.factory.jsonl` 配套 `dataset_info.json`，可交给 LLaMA-Factory。provenance.jsonl 以 split、line（从 1 开始）对应文件行，可查取材、核验结论和逐轮 token。两份 sources.json 可直接比较，训练和验证的取材节点交集为空。系统、问题、工具观察均为输入，助手的规划、代码/函数调用与最终答复才是监督目标。数据和目标部署均使用无思考正文。[swift 数据格式](https://github.com/modelscope/ms-swift/blob/v4.4.0/docs/source_en/Customization/Custom-dataset.md) · [Factory 数据格式](https://github.com/hiyouga/LLaMA-Factory/blob/v0.9.5/data/README.md)

复核成品与重建整条制作链使用不同输入。成品可直接下载本分支。若要在当前 Mac 重跑制作链，必须沿用同一累计费用账与检查点。本机位于 `dist/finetune/usage.sqlite` 与 `dist/finetune-v1/`。不要在另一工作树开空白账本继续同一笔预算。原素材放在当前工作树 data/raw，重建命令与项目 README 一致。只用 DeepSeek Flash，教师和逐事实核对员各有独立系统提示与上下文。同源评审局限见报告；智谱不用于制作训练数据。

```bash
uv sync --extra dev --extra embed --extra nexent
uv run python -m shenru.build --db data/shenru.db
export SHENRU_EMBED_OFFLINE=1 SHENRU_EMBED_THREADS=1
# 仅要继续已获预算的在线生成时装载密钥
set -a
source ~/.config/ai-keys/keys.env
set +a
# 各阶段独立运行；start/stop 是闭区间，示例为第一个120题校准批
uv run python -m ops.finetune.v1_sources --limit 120
uv run python -m ops.finetune.v1_questions --start 1 --stop 120 --workers 12
uv run python -m ops.finetune.v1_dedup --start 1 --stop 120
uv run python -m ops.finetune.v1_trace --start 1 --stop 120 --workers 12
uv run python -m ops.finetune.v1_grade --start 1 --stop 120 --workers 12
uv run python -m ops.finetune.v1_export
```

分词器的 tokenizer.json、chat_template.jinja 来自固定的 Qwen 版本。语义排重使用 BAAI/bge-small-zh-v1.5，本机已缓存。系统提示重建用 Nexent v2.8.5，运行 `uv run python -m ops.finetune.v1_prompt`；仓库内随第一轮小样保存了重建快照。[Qwen 文件](https://huggingface.co/Qwen/Qwen3.5-9B/tree/c202236235762e1c871ad0ccb60c8ee5ba337b9a) · [Nexent 渲染器](https://github.com/ModelEngine-Group/nexent/blob/v2.8.5/sdk/nexent/core/agents/prompt/composer.py)

### 复核全量成品与断点

首训采用的 341 条对话已封存于 `v0_ids.json`。以 id 与 part 共同标识一条对话；清单给出原 train/val、原行号、取材节点、标准消息摘要及两个框架的行摘要。完整合并留档位于 `data/finetune/v1/with_v0/`，训练前 324 行、验证前 17 行仍是当时同一侧的原文。训练请直接使用 `data/finetune/v1/` 根目录的四份成品。根目录已剔除新复核发现的问题；旧行的身份、侧别和排除理由见 `v0_review_exclusions.json`。新增题若把原验证节点与验证边界外节点相连就暂存，剩余问题按共享取材节点分组切分。

本机从 641–840 号的缓存接续作答与核对。从 841 号起每百道取材安排 25 道罚则，1641 号起调为 20 道并增加 5 道案例，3741 号起因近期罚则成品率下降将其取材提高到 30 道；5161–5260 号专取法规罚则补足配比；原排程保留，采用新配方的取材记录位于 dist/finetune-v1/source_full。最新授权的累计硬停线为 **200 元**，含先前费用和未结算请求预留。请求成功后以用量结算；拒绝预留、达到对话目标或账户返回 402 时即停。全量制数完成后只需读取成品。

```bash
export SHENRU_EMBED_OFFLINE=1 SHENRU_EMBED_THREADS=1
# 从最后完整批次续接；已有成品达到目标时退出
uv run python -m ops.finetune.v1_run --batch 240 --workers 12 --target 2000
uv run python -m ops.finetune.v1_export
# 复核新一版数据时使用新批次名和种子，保留已经签核的逐条记录
uv run python -m ops.finetune.v1_audit --n 60 --seed 20261201 --name audit-next-review
```

抽样工具将问题、完整观察、答案、工具重放对照写入 dist/finetune-v1。逐条核对后，在 v1 留存每行的编号、分段、通过与理由，将不通过题的编号并入 audit_veto_ids.json，再导出。通过少于 51 条时先修规则，再抽 60 条。原始账在 dist/finetune/usage.sqlite，所有请求和题材检查点均留在本机；仅复制 Git 成品到新机器不足以续接有在途费用的生产。

以下在这台 Mac 已安装两套框架的隔离环境中运行，只经过数据预处理。两种格式均逐行真实编码，超过 8192 的记录可按报告中的 split/line 回查到 provenance 的题号，剔除整题后重新核验。

```bash
dist/finetune-v1/framework-env/bin/python -m ops.finetune.v1_verify \
  --data data/finetune/v1 --tokenizer dist/finetune/tokenizer \
  --out data/finetune/v1/framework_validation.json
```

## 2. 计算预算与实例配置

下表给出预算量级。方案按 1 万题、平均 3k token、2 轮推断 8–15 小时。有效批 32 的 50 个优化步约处理 1,600 个对话行，以同样平均长度约占 2 万行次的 8%，单纯训练时间约 0.64–1.20 小时。样本较少时训练器可重复遍历数据。实际题均总 token 应把独立规划行也算入。安装、编译、评测、下载和空闲开机各按实际占用另计。[方案 §4.2](../../docs/reference/微调方案.md) · [华为云公告](https://www.huaweicloud.com/notice/2025/20250930092954881.html)

| 数据规模 | 910B 单卡推断训练小时 | 按 18.682 元/小时的计算费 |
|---|---:|---:|
| 冒烟 50 步 | 0.64–1.20 | 11.96–22.42 元 |
| 1 万题，两轮 | 8–15 | 149.46–280.23 元 |
| 1.5 万题，两轮 | 12–22.5 | 224.18–420.35 元 |

进入华为云控制台，地域选「西南－贵阳一」，ModelArts → 开发环境 → Notebook → 创建。选择公共池按需、单节点 `modelarts.bm.npu.arm.1snt9b1`，单张 Ascend 910B4。镜像选 `pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b`。记录订单页的实际单价、资源 ID 和开机时间。先设足以覆盖安装与冒烟的自动停止时间，正式训练前按实测修正。上次推理用 50 GB 托管工作盘，基座四个分片共 19,306,310,880 字节。本次建议工作盘预留约 100 GB 用于环境、权重、缓存和断点，合并与 GGUF 放回本机另备约 65 GB 可用磁盘。存储按所选容量另计。[Notebook 入门](https://support.huaweicloud.com/qs-modelarts/modelarts_06_0034.html) · [项目选型与账单](../../docs/reference/昇腾真机推理实测.md)

## 3. 上传、安装与权重

先在 Mac 把 `ops/finetune` 与**审核后的** `data/finetune/v1` 中的训练文件、验证文件、来源和数据集定义打包，模板如下。用 JupyterLab 左侧文件面板上传到工作盘，在终端解包。密钥、题库、排重近邻及在线调用账本均留在 Mac。云上监督训练读取静态 JSONL。

```bash
# Mac，在仓库根
tar -czf dist/train-input.tgz ops/finetune data/finetune/v1/{train,val}.{swift,factory}.jsonl data/finetune/v1/{dataset_info.json,provenance.jsonl}
# 以下在未来的 Notebook 终端
mkdir -p /home/ma-user/work/finetune
cd /home/ma-user/work/finetune
tar -xzf /home/ma-user/work/train-input.tgz
npu-smi info
bash ops/finetune/setup_npu.sh swift
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
source env-swift/bin/activate
python -c "from modelscope import snapshot_download; snapshot_download('Qwen/Qwen3.5-9B', local_dir='model', max_workers=8)"
export MODEL="$PWD/model" DATA_DIR="$PWD/data/finetune/v1"
python ops/finetune/train.py --model "$MODEL" --data-dir "$DATA_DIR"
```

环境虚拟目录继承镜像自带的 Python 3.12、torch 2.10.0、torch_npu 2.10.0.post4，使用约束文件锁住基础包。Ascend 的 26.1.0 兼容表列有 torch_npu 2.10.0.post4 / torch 2.10.0 / CANN 9.1.0。镜像前一次已跑通推理。[昇腾官方兼容表](https://github.com/Ascend/pytorch/blob/master/COMPATIBILITY.en.md) · [镜像安装记录](../ascend/install_910b.md) · [魔搭模型页](https://modelscope.cn/models/Qwen/Qwen3.5-9B)

**训练组合未核实。** 这里固定 swift 4.4.0；上游举例为四张 910B3 的 Qwen3.5-4B。线性注意力补丁内置，上游精度对齐的组合为 torch 2.9.0、MindSpeed 0.16.0、FLA 0.4.2、triton-ascend 3.2.1、Transformers 5.2.0。本版本源码跳过导入期 FLA 探测，GDN 走 MindSpeed；文档举例写 `mindspeed.lite.ops`，4.4.0 源码实际导入 `mindspeed.ops.triton`。脚本按源码检查导入和实际绑定。3.2.2 是以往指定镜像推理用过的 Ascend Triton 版本。依赖解析、MindSpeed 算子或梯度路径若报错，保留完整日志、`pip freeze`、首个异常、卡型和版本；未走完 50 步并得到有限 loss 前，单卡 9B 训练兼容性仍待验证。[上游 NPU 指南](https://github.com/modelscope/ms-swift/blob/v4.4.0/docs/source_en/BestPractices/NPU-support.md) · [GDN 实现](https://github.com/modelscope/ms-swift/blob/v4.4.0/swift/model/chunk_gated_delta_rule.py) · [补丁入口](https://github.com/modelscope/ms-swift/blob/v4.4.0/swift/model/npu_patch/model.py)

## 4. 先 50 步，再正式训练

```bash
set -o pipefail
mkdir -p logs
OUTPUT=output/smoke-01 bash ops/finetune/smoke_50.sh 2>&1 | tee logs/smoke-01.log
```

`output/smoke-01/steps.jsonl` 每个优化步一行。计时从训练开始至第 50 步结束，使用同步后的非填充输入 token 和分配器峰值；另开终端用 `npu-smi info` 看整卡占用。留意日志里的梯度、loss、可训练参数和 checkpoint。出现 OOM 时保留失败记录，检查实际长度，先用经排重和审核的短样本在 4k 上定位；改变长度后需重测吞吐。不能直接截掉结尾答案或工具观察。按实测吞吐修正上表，再比较剩余预算。换入全量审核数据后，用该数据的题均 token 重新计算。[HF 训练计量参数](https://github.com/huggingface/transformers/blob/v5.2.0/src/transformers/training_args.py) · [swift 回调](https://github.com/modelscope/ms-swift/blob/v4.4.0/swift/callbacks/base.py)

```bash
python ops/finetune/smoke_meter.py output/smoke-01/steps.jsonl --mean-tokens 3000
# 将 3000 替换为全量 provenance.jsonl 中训练部分每道题各行 tokens 之和的平均值
python ops/finetune/train.py --model "$MODEL" --data-dir "$DATA_DIR" --output output/formal --run 2>&1 | tee logs/formal.log
```

单卡 bf16，秩 16、alpha 32、dropout 0.05、全部语言线性层，冻结视觉塔与投影层。学习率 1e-4，cosine 调度，预热 4%，两轮，单设备微批 1、累积 32、最长 8192。训练程序在数据为空时退出。每 50 步保存，保留最近三个断点。停止后重新进入相同环境，用 `find output/formal -name trainer_state.json` 查看带优化器状态的目录，以最高已完整写入的 `checkpoint-N` 续训，沿用原基座、数据、配方与输出目录。[方案 §1.5](../../docs/reference/微调方案.md) · [swift 参数](https://github.com/modelscope/ms-swift/blob/v4.4.0/swift/arguments/tuner_args.py)

```bash
python ops/finetune/train.py --model "$MODEL" --data-dir "$DATA_DIR" --output output/formal --resume "$CHECKPOINT" --run
```

**备选路线。** 同一 Notebook 下 `bash ops/finetune/setup_npu.sh factory` 建立独立环境，`source env-factory/bin/activate` 后执行 `python ops/finetune/train.py --route factory-npu --model "$MODEL" --data-dir "$DATA_DIR" --output output/factory --run`。Factory v0.9.5 发布记录包含 Qwen3.5 的 NPU 部分旋转位置编码和混合注意力适配；其默认 NPU requirements 固定 torch 2.7.1 / torch-npu 2.7.1.post4，Dockerfile 使用 CANN 9.0.0、Python 3.11。这里按本次镜像约束安装框架，v0.9.5 传统 CLI、该镜像与 9B 的组合未核实。NVIDIA 对照在另一个有 bf16 CUDA PyTorch 的环境安装同一 Factory 标签，执行相同命令，将路线改为 `factory-cuda`。转换器同时生成 ShareGPT 字段定义。[发布记录](https://github.com/hiyouga/LLaMA-Factory/releases/tag/v0.9.5) · [NPU 适配变更](https://github.com/hiyouga/LlamaFactory/pull/10421) · [NPU 依赖](https://github.com/hiyouga/LLaMA-Factory/blob/v0.9.5/requirements/npu.txt) · [官方镜像构建](https://github.com/hiyouga/LLaMA-Factory/blob/v0.9.5/docker/docker-npu/Dockerfile) · [Qwen 模板](https://github.com/hiyouga/LLaMA-Factory/blob/v0.9.5/src/llamafactory/data/template.py)

## 5. 取回适配器和核销费用

在终端用 `find output -name adapter_config.json` 确认选择的正式 checkpoint；同目录应有非空的 `adapter_model.safetensors`。保留基座版本、训练配置、分词配置、日志、环境清单和步数。若要续训，连同优化器状态和 `trainer_state.json` 一起取回。用下列命令打包，再从 JupyterLab 文件面板下载归档和摘要到 Mac，在本机核对 SHA-256、列出归档内容后才回收实例。

```bash
tar -czf shenru-lora.tgz "$CHECKPOINT" logs swift-freeze.txt
sha256sum shenru-lora.tgz > shenru-lora.tgz.sha256
# Mac，在下载目录
shasum -a 256 -c shenru-lora.tgz.sha256
tar -tzf shenru-lora.tgz
```

回到贵阳一的 Notebook 列表，按记录的实例 ID 停止。确认状态为 STOPPED 和计算计费项结束，再删除已备份的实例。查看绑定工作盘与另行创建的磁盘、OBS 等资源是否仍需保留；停止后的持久存储可能继续计费。核对列表、费用中心 → 账单明细，按区域、资源 ID、账期分别核对计算和存储，等最后一个计费段入账并保留回执。上次实测按此办法核实计算现金支出 23.90 元、存储 0.08 元，本次没有云账单。[上次回收与账单](../../docs/reference/昇腾真机推理实测.md#费用和资源回收) · [Notebook 存储计费](https://support.huaweicloud.com/price-modelarts/modelarts_05_0109.html)

## 6. Mac 合并、GGUF、Ollama 与验收

本机准备与训练相同版本的基座和适配器，先在独立环境安装兼容的 torch、Transformers 5.2.0、PEFT 和 accelerate。构建 llama.cpp 的量化命令，并安装 **该 checkout** 的 Python 转换依赖。`EXPORT_DIR` 设为新目录，三个子命令可在对应产物准备好后分别执行。磁盘或内存不足时，合并可在以后获准的 Notebook 上完成，将整个 merged 目录下载到本机。[PEFT 合并](https://huggingface.co/docs/peft/developer_guides/lora) · [llama.cpp 文本转换器](https://github.com/ggml-org/llama.cpp/blob/212c547fe908b288f6659d48741e6ffac1ff409c/convert_hf_to_gguf.py)

```bash
git clone https://github.com/ggml-org/llama.cpp.git llama.cpp
git -C llama.cpp checkout 212c547fe908b288f6659d48741e6ffac1ff409c
export LLAMA_CPP="$PWD/llama.cpp"
cmake -S "$LLAMA_CPP" -B "$LLAMA_CPP/build"
cmake --build "$LLAMA_CPP/build" --target llama-quantize -j 4
export MODEL="$PWD/model" ADAPTER="$CHECKPOINT" EXPORT_DIR="$PWD/dist/shenru-export"
bash ops/finetune/export.sh merge
python -m venv "$EXPORT_DIR/conversion-env"
source "$EXPORT_DIR/conversion-env/bin/activate"
python -m pip install -r "$LLAMA_CPP/requirements/requirements-convert_hf_to_gguf.txt"
bash ops/finetune/export.sh gguf
ollama pull qwen3.5:9b
bash ops/finetune/export.sh ollama
```

默认输出模型名 `shenru-sft:q4_k_m`。导入脚本用 `ollama show --modelfile qwen3.5:9b` 读取官方配置，只替换 FROM。核对本机 `ollama show shenru-sft:q4_k_m` 中量化为 Q4_K_M，然后用开发题检查一个函数调用、一个 Nexent 代码调用和最终标签。单独启动本机服务时执行 `OLLAMA_CONTEXT_LENGTH=24576 ollama serve`。使用与线上一致的上下文长度（项目基线 24,576）及无思考配置，记下 Ollama 版本。若新版官方模板依赖专用渲染器或视觉投影，先核对文本消息的模板、终止符及首轮工具调用；导入成功只是加载验收。[Ollama 导入 GGUF](https://docs.ollama.com/import) · [Modelfile 参考](https://docs.ollama.com/modelfile) · [llama.cpp 量化](https://github.com/ggml-org/llama.cpp/blob/master/tools/quantize/README.md)

训练期按 v1 的取材节点留出约 5%（val 文件）比较验证损失并选存档点。旧题开发 40 加扩充开发前 60 共 100 题，以及 heldout、blind_a、blind_b，只作历史对照，记录“题目未进训练，但知识点与训练数据有重合”。冻结训练数据之后，由看不到训练数据的出题者另出一套新盲题。锁定存档点并导入 Q4_K_M + Ollama 后，最终验收只用这套新题一次；同时单测通用能力退步。本轮未混通用语料。下面是旧套题的命令预览，未来原口径在线评审的端点和预算单独核定。

```bash
uv run python -m ops.finetune.evaluate --backend vllm --model shenru-bf16 --tag bf16-01 --split dev100 --run
uv run python -m ops.finetune.evaluate --model shenru-sft:q4_k_m --tag q4-01 --split dev100 --run --score
for group in heldout blind_a blind_b; do
  uv run python -m ops.finetune.evaluate --model shenru-sft:q4_k_m --tag q4-final --split "$group" --run --score
done
```

`dist/finetune-eval/<tag>/<split>/` 存配置、原始答卷、原版 E5 评分和 `diagnostics.json`。五类失败分别查以下读数。

| 失败方式 | 复核位置与分母 |
|---|---|
| 规划格式错误 | 规划合格题 / 总题数；答卷的 plan.output 和 queries 可定位解析失败 |
| 过度思考或空答 | 空答题 / 总题数，再查 usage、输出上限、error；单凭空答不能归因为思考耗尽 |
| 取证不齐 | 对实际工具回执调用原版 measure，读依据全中题及标准锚点全中题 / 总题数；案例题原口径单独处理 |
| 漏清单、拒答后多说 | 回答逐字覆盖点数 / 工具要求点数是保守代理，人工复核同义改写。原口径评分同时看金标要点覆盖、拒答后命中禁止内容题数 / 拒答样本数；禁止项外的多说另抽阅 |
| 案例、多跳题弱 | 原版 score JSON 的“分题型”下比较 case 与 multihop 的严格正确率，保留题数与基线 |

实用口径第二版另看可用、误导、严重错误；新答卷传给 `eval.e5_practical.score_file` 的独立目录，避免覆盖历史结果。正式验收另做原版与微调版相同的通用能力回归、小样 Nexent 真实解析和最终部署的业务回放。[原评分程序](../../eval/e5_qa.py) · [取证指标](../../eval/pack_iter4.py) · [实用口径](../../eval/e5_practical.py)
