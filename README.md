> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 岩土化学锚栓植筋胶查询纠错与固化词典换版 (`anchor_resin_query`)

面向结构加固施工员检索化学锚栓与植筋胶俗称时的查询纠错、低温固化词典换版与潮湿钻孔错代阻断后端引擎。全系统基于 **Python 3.11 纯标准库**构建，零第三方依赖，支持命令行（CLI）与标准库多线程 HTTP JSON 服务（默认映射宿主机 `20004` 端口）。

## 核心能力与子包架构

`src/anchor_resin_query/` 下包含 8 个物理独立的业务子包与顶层编排/持久化/服务模块：

1. `anchor_term_lexer`：查询规范化与字符/UTF-8 字节级偏移保真（处理 UTF-8 BOM、零宽字符、全角符号、组合字符与 Emoji）。
2. `cure_temp_norm`：锚栓规格（`M8..M36`）与钢筋直径、`-10..+40°C` 胶凝/完全固化时间插值、拉拔力 `kN` 与黏结应力 `MPa` 归一化。
3. `mortar_alias_tree`：胶黏剂俗称同义词图的 Tarjan SCC 强连通分量拆环、长度归一化且禁止 n-gram 重复的受限束搜索改写树（阻断向低强度不饱和聚酯的降级替代），附 `config_hash` 缓存。
4. `wetbore_compat_gate`：潮湿孔、积水孔、顶孔倒挂施工工况相容性校验与 UTC 半开区间 `[start, end)` 生效时间窗及重叠冲突检测，附 `config_hash` 缓存。
5. `resin_rank_cal`：平移 LogSumExp / Softmax（`±500` 极端 Logits 经 `Decimal` 高精度核对）、温度缩放概率校准（降低 ECE）与 Helmholtz 自由能 OOD 分布外拒识。
6. `anchor_lexicon_hub`：基于 SQLite WAL + `BEGIN IMMEDIATE` 乐观锁的固化词典发布、灰度与回滚中心，换版时联动失效下游缓存。
7. `mortar_receipt_log`：SHA-256 哈希链审计回执台账，支持 `config_hash` 缓存与临时文件 `fsync` + `os.replace` 原子导出及不可写路径安全降级。
8. `anchor_recall_probe`：离线检索评测（MRR、NDCG@k、Recall@k），显式区分空相关集、空预测集与全负样本桶安全状态码。

## 快速运行

### 1. 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. CLI 结构化命令

```bash
# 运行标准与退化全链路演示
PYTHONPATH=src python3 -m anchor_resin_query.cli demo
PYTHONPATH=src python3 -m anchor_resin_query.cli degraded

# 单条查询改写与潮湿孔阻断检查
PYTHONPATH=src python3 -m anchor_resin_query.cli rewrite --query "\ufeffＭ１６ 湿孔 玻璃管胶 －５℃ 28kN" --wetbore wet

# 词典发布 / 灰度 / 回滚与探测
PYTHONPATH=src python3 -m anchor_resin_query.cli lexicon status
PYTHONPATH=src python3 -m anchor_resin_query.cli probe --input sample_data/offline_eval_queries.json
```

### 3. 启动 HTTP 服务或 Docker Compose

```bash
# 本地启动 HTTP JSON API
PYTHONPATH=src python3 -m anchor_resin_query.server --host 0.0.0.0 --port 8000

# 或通过 Docker Compose 启动（暴露宿主机 20004 -> 容器 8000）
docker compose up --build -d
curl -s http://127.0.0.1:20004/healthz
curl -s http://127.0.0.1:20004/routes
```
