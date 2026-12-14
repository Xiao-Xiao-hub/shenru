# 慎入的 openEuler 离线容器

在仓库根目录执行以下命令。构建需要网络、Docker Buildx、Compose 和参赛代码数据包中的完整 `data/raw/`。从 Git 检出的工作区另含种子数据、题库和 Python 依赖锁。已有本机原始资料时，可将整个目录复制到新工作区的 `data/raw/`。

## 构建镜像

在 Apple Silicon 上先运行 `orb start`。原生 ARM64 与模拟 AMD64 分别加载到本地，可以同时保留两套镜像。

```sh
docker buildx build --build-arg SOURCE_REVISION="$(git rev-parse HEAD)" --platform linux/arm64 --load -t shenru:openeuler -f ops/container/Dockerfile .
docker buildx build --build-arg SOURCE_REVISION="$(git rev-parse HEAD)" --platform linux/amd64 --load -t shenru:openeuler-amd64 -f ops/container/Dockerfile .
```

需要一次输出两个架构时，可在支持多平台输出的 Buildx 构建器上生成 OCI 归档。

```sh
docker buildx build --build-arg SOURCE_REVISION="$(git rev-parse HEAD)" --platform linux/arm64,linux/amd64 --output type=oci,dest=shenru-openeuler.tar -f ops/container/Dockerfile .
```

镜像使用按摘要固定的 openEuler 24.03 LTS SP4 和 Python 3.13.4。构建阶段按 `uv.lock` 安装项目与依赖，从种子和原始资料生成 SQLite 图谱，再登记四个演示作业。运行阶段包含测试、评测入口和中文表单字体。RapidOCR 的三个 ONNX 文件随锁定的 1.4.4 安装包装入镜像。

## 准备向量模型

两个架构共用一份只读缓存，可单独校验、拷贝和复用约 90 MiB 的模型。本次固定 Qdrant 发布的 BGE 小型中文 ONNX 模型快照。首次在联网机器上运行以下命令，已有相同快照时可直接执行校验。

```sh
export SHENRU_EMBED_CACHE="${SHENRU_EMBED_CACHE:-$HOME/.cache/shenru-embed}"
mkdir -p "$SHENRU_EMBED_CACHE"
docker run --rm -e HF_HUB_OFFLINE=0 -v "$SHENRU_EMBED_CACHE:/models" shenru:openeuler \
  python -c 'from huggingface_hub import snapshot_download; snapshot_download("Qdrant/bge-small-zh-v1.5", revision="46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59", cache_dir="/models", allow_patterns=["*.json", "model_optimized.onnx"])'
docker run --rm --network none -v "$SHENRU_EMBED_CACHE:/models:ro" shenru:openeuler \
  sh -ec 'cd "$SHENRU_EMBED_MODEL_PATH"; echo "1294ea4b6331115a353d81f96b85e8c8d7fdcc284453d5b2fab5b016230aad38  model_optimized.onnx" | sha256sum -c -'
```

离线机器需同时获得其对应架构的镜像和整个缓存目录，拷贝时保留相对符号链接。容器通过固定快照路径加载模型，默认启用离线模式。

## 启动和调用

```sh
docker compose -f ops/container/compose.yaml up -d --no-build --pull never
uv run --locked python ops/container/probe.py
docker compose -f ops/container/compose.yaml stats --no-stream
docker compose -f ops/container/compose.yaml down
```

浏览器打开 `http://127.0.0.1:8900/`。资产、图谱和决策服务分别使用 8901、8902、8903，支持 `/sse` 与 `/mcp`。查看端和 MCP 共享命名卷中的图谱，空卷首次启动时从镜像初始化，后续启动沿用卷里的作业和结论。宿主机联调用普通桥接网络，仅向宿主机回环地址发布端口。此模式允许容器出站，完全断网的评测单独使用 `--network none`。宿主机探针使用 MCP 客户端完成握手、列工具并核对法规依据和作业结论。宿主机首次安装探针依赖时需要联网。

宿主机回环映射用于联调。要复核断网条件下的接口，可在同一容器内启动两个进程，并使用相同探针访问容器回环地址。

```sh
docker run --rm --network none -v "$SHENRU_EMBED_CACHE:/models:ro" shenru:openeuler sh -ec '
  python -m shenru.mcp.server --db /state/shenru.db --host 127.0.0.1 --base-port 8901 >/tmp/mcp.log 2>&1 &
  python -m shenru.web --db /state/shenru.db --port 8900 >/tmp/viewer.log 2>&1 &
  python -c "import socket,time
for port in range(8900,8904):
    for attempt in range(60):
        try:
            with socket.create_connection((\"127.0.0.1\", port), timeout=.5): break
        except OSError: time.sleep(.5)
    else: raise RuntimeError(port)"
  python ops/container/probe.py'
```

## 离线验证与对照

每次使用新的空输出目录，保留此前的结果。下例中每个容器有独立的图谱副本，网络模式为 `none`。运行器会核对容器只有回环网卡，记录每条命令的退出码、耗时和整次容器峰值内存。ARM64 默认依次运行普通测试、OCR 实测、E1–E4 和二十题向量检索。

```sh
out="$PWD/eval/results/arm64/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$out/arm64" "$out/amd64"
docker run --rm --network none --platform linux/arm64 \
  -v "$SHENRU_EMBED_CACHE:/models:ro" -v "$out/arm64:/app/eval/results" \
  shenru:openeuler python ops/container/verify.py
docker run --rm --network none --platform linux/amd64 \
  -v "$SHENRU_EMBED_CACHE:/models:ro" -v "$out/amd64:/app/eval/results" \
  shenru:openeuler-amd64 python ops/container/verify.py e1 e2 e3 e4 vector
python3 ops/container/compare.py "$out/arm64" > "$out/仓库基线对比.json"
python3 ops/container/compare.py "$out/arm64" --reference "$out/amd64" > "$out/跨架构对比.json"
```

逐项对照保留数组顺序、绝对路径、运行时间和原始数值。向量检索从 `data/eval/e5_qa_dev2.jsonl` 取前二十题，分别从空向量表生成索引，按余弦相似度取前十名，同分按节点编号排序。每题记录节点、分数、排名交集和最大绝对分差。

### 用固定索引单独比较查询

在上文创建的 `$out` 下制作 SQLite 快照。随后两个架构各读一份相同的快照，独立编码问题并返回原始得分。这个对照和上面的独立建索引对照分别保存。

```sh
mkdir -p "$out/index" "$out/index-arm64" "$out/index-amd64"
docker run --rm --network none --platform linux/arm64 \
  -v "$SHENRU_EMBED_CACHE:/models:ro" -v "$out/index:/export" shenru:openeuler \
  python -c 'from shenru.store import Store; from shenru.embed import VectorIndex; import sqlite3; s=Store("/state/shenru.db"); VectorIndex(s).similarities("监护人员"); s.db.backup(sqlite3.connect("/export/shenru.db"))'
for arch in arm64 amd64; do
  image=shenru:openeuler
  if [ "$arch" = amd64 ]; then image=shenru:openeuler-amd64; fi
  docker run --rm --network none --platform "linux/$arch" -v "$SHENRU_EMBED_CACHE:/models:ro" \
    -v "$out/index:/reference:ro" -v "$out/index-$arch:/app/eval/results" "$image" \
    sh -ec 'cp /reference/shenru.db /state/shenru.db && python ops/container/verify.py vector'
done
```

全部验证结束后执行 `orb stop`。
