# openGauss 图谱存储适配

慎入的知识图谱把作业义务、规范条款、罚则、处罚案例和事故调查中的认定连在一起。法规有生效日和失效日，图谱也有自己的修订版本。一次查询既可以问「2025 年当天适用哪一条」，也可以问「第 1 版图谱当时记录了什么」。企业将多个服务进程接到一份数据库时，同样需要保留这两条时间轴、变更预览、作业结论和依赖台账。

## 启用与切换

默认运行 `uv sync` 即可使用 SQLite。日常单机离线、比赛演示或随资料交付一份可复制的库文件，直接保留 SQLite。已有 openGauss 运维环境、多个服务要共用图谱，或希望在数据库内执行关系遍历和向量检索时，可以选择 openGauss。

企业部署先准备空的 **PG 兼容模式**数据库及应用账号。账号需要在目标 schema 建表，演示和评测还会创建会话临时表。连接串通过仓库外的环境文件设置为 `SHENRU_PG_DSN`。本次使用 Windows PowerShell，以下命令从项目根目录执行。要复用本机的验证库，先运行 `docker start shenru-opengauss`。

```powershell
uv sync --extra dev --extra embed --extra nexent --extra opengauss
# 本次验证环境的加载脚本。其他部署可由自己的服务环境提供 SHENRU_PG_DSN。
. '<工作目录>\run\adapt-opengauss\load-env.ps1'
$env:SHENRU_STORE = 'opengauss'
# 仅在空库首次建图。本次验证库已经建好，可以直接执行下文的查询。
.\.venv\Scripts\python.exe -m shenru.build --raw <工作目录>\data\raw
```

构建、MCP 和网页进程使用同一组环境变量。持久图谱的位置由连接串的数据库和搜索路径决定。`Store()` 在两个后端都创建独立的临时图谱；在 openGauss 下，表随连接关闭释放。使用 `Store("data/shenru.db")` 或正常的服务入口可重新打开持久图谱。切回 SQLite 时将 `SHENRU_STORE` 设为 `sqlite` 或移除该变量，程序继续打开原 SQLite 文件。需要把同一套种子和原始资料装入另一个后端时，先建空库，再执行构建；切换变量本身不会搬运历史作业或人工修订。

其他机器可把 `SHENRU_PG_DSN` 写成 `host=db.example port=5432 dbname=shenru user=shenru_app`，并从仓库外环境文件加载相应的 `PGPASSWORD`。同一数据库内需要多份独立持久图谱时，先创建各自的 schema，再在连接串中设置 `options='-c search_path=模式名'`。本次用 `docker run` 的 `--memory 2g --memory-swap 2g --cpus 2` 限制验证容器，只映射宿主机的回环端口。

2026 年 11 月 22 日实测使用 Docker Hub 的 `opengauss/opengauss-server:7.0.0-RC3.B025`（amd64）。镜像摘要为 `sha256:d554be1b8b08165a8b19348f0ca236b5d61a4832ffadac0340ded973c34f38e4`。容器内存和内存加交换空间总量均为 2,147,483,648 字节，CPU 配额为 2 核。驱动 `psycopg2-binary 2.9.13` 随可选依赖组安装。openGauss 使用木兰宽松许可证第 2 版；驱动使用 LGPL-3.0-or-later，附 OpenSSL 链接例外。两者已在依赖登记脚本中纳入适配范围。[官方镜像标签](https://hub.docker.com/r/opengauss/opengauss-server/tags) · [openGauss 源代码与许可](https://github.com/opengauss-mirror/openGauss-server) · [Psycopg 许可](https://www.psycopg.org/docs/license.html)

## 双后端验证

两个后端均通过 **293 项测试**，各有 2 项 OCR 专项按项目默认配置未选中。SQLite 用时 111.57 秒，openGauss 用时 1868.52 秒。建图后两端都处于第 2 版，包含 4,266 个现行节点、8,466 条现行边。

| 评测与输入 | 核对的主要结果（两端相同） | 每端结果字段数 | 实际差异 |
| --- | --- | ---: | --- |
| E1，2024 年切分 | 48 件测试案例；完整方法 F1 0.640，首位命中率 0.812 | 2,723 | 0 |
| E1，2025 年切分 | 26 件测试案例；完整方法 F1 0.633，首位命中率 0.846 | 1,435 | 0 |
| E2，40 份报告 | 26 份测试报告的环节 F1 0.841，认定找到率 0.913 | 2,670 | 0 |
| E3，事实直接核查 | 60 套材料、88 个缺陷实例；F1、状态一致率、决策准确率均为 1.0 | 276 | 0 |
| E3，表单端到端 | 651 个文件；解析异常 0；F1、状态一致率、决策准确率均为 1.0 | 281 | 仅生成和解析耗时 |
| E4，60 份作业、7 次更新 | 7 次选择性重算均与全量重算一致；U4 重算 179 条，占 4.85% | 110 | 仅选择性和全量重算耗时 |

比较时解析 JSON，保留数组顺序，逐项核对字段名、值和列表长度。E3 表单的 `render_seconds_per_case`、`parse_seconds_per_case` 和 E4 各事件的 `seconds_selective`、`seconds_full` 是实测墙钟时间，保留在原始文件内。评分、计数、逐例排序及事件结论的差异均为零。逐项统计与摘要 · SQLite 原始结果 · openGauss 原始结果

另外核对了按主键排序后的全部 4,282 行节点修订、8,466 行边、12,600 个锚点、4,170 行出处及 261 个资产的业务列。两端逐表 SHA-256 相同；资产创建时刻按实际写入时间生成，未计入业务列。openGauss 的默认语言排序会把混合大小写及标点的编号排在不同位置，适配后的文本列使用 `COLLATE "C"`。锚点另保留按资产分组的写入顺序，覆盖替换锚点的情况。

两端使用同一工作区（基线提交 `5021f2a`）、相同原始资料和题库、Python 3.14.5 及 `PYTHONHASHSEED=0`。E1 保留两个时间切分、调参过程、五种方法和按案例排列的预测。E2 比较开发集和测试集各配置的逐份报告。E3 比较事实直送和实际生成、解析 docx/xlsx 的两条路径。E4 比较全部七个事件，包括日期、版本、重算数量、决策变化和全量核验结果。

在上述 PowerShell 环境中依次执行以下命令即可复现。分别用两个后端运行，保留每次写入 `eval/results/` 的 JSON；E1、E2 也支持 `--out` 指定输出目录。全套测试采用项目默认标记；另行启用的 OCR 专项不在本次依赖组内。

```powershell
$env:PYTHONHASHSEED = '0'
$py = '.\.venv\Scripts\python.exe'
& $py -m pytest -q --basetemp (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
& $py -m eval.e1_violation --raw <工作目录>\data\raw --split 2024-01-01
& $py -m eval.e1_violation --raw <工作目录>\data\raw --split 2025-01-01
& $py -m eval.e2_incidents --raw <工作目录>\data\raw
& $py -m eval.e3_check
& $py -m eval.e3_files
& $py -m eval.e4_evolution
```

## 从安全监护义务追溯到事故

下面查询部令第 13 号第五条第一款的监护义务。沿「规定于、适用罚则、违法引用、处罚依据、涉及管理环节、包含调查认定」六类关系双向找三跳，保留每个节点的最少跳数。同一条款既可能通过案例抵达，也可能由义务直接抵达。

```python
from shenru.store import Store

store = Store("data/shenru.db")
try:
    rows = store.related_nodes(
        "OB.MEM13-2023.A5.P1", 3,
        rels=["stated_in", "penalized_by", "violates", "cites_basis", "about", "has_finding"],
    )
finally:
    store.close()
```

openGauss 端执行递归 SQL。下例展示本例的核心查询；方法另支持在每一步按图谱版本和现实有效期筛选。递归项按「节点、深度」去重，末尾取最短深度，起点不计入结果。

```sql
WITH RECURSIVE walk(node_id, depth) AS (
    SELECT CAST('OB.MEM13-2023.A5.P1' AS text) COLLATE "C", 0
    UNION
    SELECT n.node_id, w.depth + 1
    FROM walk w
    JOIN edges e ON e.src = w.node_id OR e.dst = w.node_id
    JOIN nodes n ON n.node_id =
        CASE WHEN e.src = w.node_id THEN e.dst ELSE e.src END
    WHERE w.depth < 3 AND e.removed_in IS NULL AND n.removed_in IS NULL
      AND e.rel IN ('stated_in','penalized_by','violates','cites_basis','about','has_finding')
)
SELECT node_id, MIN(depth) AS hops
FROM walk GROUP BY node_id HAVING MIN(depth) > 0
ORDER BY hops, node_id;
```

两端按最少跳数及节点编号排序后，204 行的编号、类型、标签和深度逐项一致。其中有 17 个条款节点（罚则也以条款存储）、5 个处罚案例、54 起事故，另有 101 条调查认定、19 个管理环节和 8 条关联义务。原有 Python 方法 `Service.kg_path` 在同一实库图谱上还原了以下四条路径。

| 终点 | 最少跳数 | 实际路径 |
| --- | ---: | --- |
| 义务依据 `MEM13-2023#A5.P1` | 1 | 义务 → 规定于 → 第五条第一款 |
| 罚则 `MEM13-2023#A21.P1.I1` | 1 | 义务 → 适用罚则 → 第二十一条第一款第一项 |
| 处罚案例 `PC.P0046` | 2 | 义务 → 罚则 ← 引用该处罚依据的案例 |
| 事故 `INC.R0003` | 3 | 义务 → 安全监护 ← 调查认定 `FND.R0003.2` ← 事故 |

## 向量检索与查询耗时

本次用 Windows 客户端连接 Docker Desktop 里的 openGauss，SQLite 使用本机磁盘。建图各测一次；节点点查、按日期取义务、三跳查询分别重复 51、21、5 次，取中位数。测量期间机器还在运行验证任务，耗时反映这台机器当次的部署条件。

| 操作 | SQLite | openGauss |
| --- | ---: | ---: |
| 原始资料完整建图 | 45.06 秒 | 120.37 秒 |
| 按编号读取监护义务 | 0.119 毫秒 | 1.042 毫秒 |
| 读取 2025-01-01 有效的义务 | 1.469 毫秒 | 2.787 毫秒 |
| 该义务的三跳查询 | 155.79 毫秒 | 165.28 毫秒 |
| 向量检索前十，中位耗时 | 22.24 毫秒 | 40.96 毫秒 |

镜像实测有 DataVec 的 `vector` 类型与 `<->`、`<#>`、`<=>` 算子。两端各自用 fastembed 的 CPU 执行器为 2,310 个义务及条款生成 bge-small-zh-v1.5 的 512 维向量。按文件顺序取 `data/eval/e5_qa_dev2.jsonl` 前 30 题，只输入题面。索引同步并预热后，每题各测一次，计时包括问题编码、检索及返回编号，不含建索引。前十集合重合 300/300（100.0%），其中 30/30 题的十个编号连顺序也相同。这里做精确检索，未建立近似向量索引。SQLite 逐题前十 · DataVec 逐题前十

DataVec 端将 fastembed 在 CPU 上产生的归一化向量存入 `vector` 列，在 SQL 中按负内积排序。取前十时由数据库执行 `LIMIT 10`。SQLite 沿用原有 float32 字节缓存和 NumPy 矩阵乘法。两端以模型名、节点编号和内容哈希判断是否需要补算；删除或拒绝的节点会退出检索候选。[DataVec 向量算子](https://docs.opengauss.org/en/docs/7.0.0/datavec/vector_functions_and_operators.html)

安装 `embed` 依赖并备好模型缓存后，可用以下代码复现单题检索。把 `SHENRU_EMBED_OFFLINE` 设为 `1` 即可只使用已有模型文件。

```python
from shenru.embed import VectorIndex
from shenru.store import Store

store = Store("data/shenru.db")
try:
    index = VectorIndex(store, model="BAAI/bge-small-zh-v1.5")
    scores = index.similarities("有限空间作业由谁监护？", limit=10)
    for node_id, score in scores.items():
        print(node_id, score)
finally:
    store.close()
```
