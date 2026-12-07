# 岩土化学锚栓植筋胶查询纠错与固化词典换版 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐
- 工程定位：面向结构加固工程的纯 Python 3.11 标准库查询改写与固化词典版本治理引擎，将俗称纠错、低温固化曲线归一、图改写束搜索、潮湿钻孔阻断、概率校准拒识与 SQLite WAL 换版缓存联动整合于单服务 CLI/HTTP 后端。
- 目标场景：加固施工员在低温、潮湿/积水钻孔、顶孔倒挂等现场工况下输入俗称或错别字查询（如玻璃管药水、大红管、冬施胶、湿孔胶），系统输出可承载结构锚固的环氧乙烯基或改性环氧改写树，并拦截普通不饱和聚酯错代。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `anchor_term_lexer` | 查询文本规范化、全半角/BOM/零宽/Emoji 清洗及字符与 UTF-8 字节偏移保真 | `AnchorTermLexerService.tokenize` | `src/anchor_resin_query/anchor_term_lexer/` | `tests/test_anchor_term_lexer.py` |
| `cure_temp_norm` | 化学锚栓（M8..M36）与钢筋直径、`−10..+40°C` 胶凝固化曲线、拉拔力 `kN` 归一 | `CureTempNormService.normalize_tokens` | `src/anchor_resin_query/cure_temp_norm/` | `tests/test_cure_temp_norm.py` |
| `mortar_alias_tree` | 胶黏剂别名图 Tarjan SCC 拆环、长度归一化防重复束搜索与弱黏结降级拦截 | `MortarAliasTreeService.expand_rewrites` | `src/anchor_resin_query/mortar_alias_tree/` | `tests/test_mortar_alias_tree.py` |
| `wetbore_compat_gate` | 潮湿/积水/顶孔工况相容性校验与 UTC 半开 `[start, end)` 生效窗冲突检测 | `POST /api/compat/check` | `src/anchor_resin_query/wetbore_compat_gate/` | `tests/test_wetbore_compat_gate.py` |
| `resin_rank_cal` | 平移 LogSumExp/Softmax 稳健打分、温度缩放校准与 Helmholtz 自由能 OOD 拒识 | `ResinRankCalService.score_and_calibrate` | `src/anchor_resin_query/resin_rank_cal/` | `tests/test_resin_rank_cal.py` |
| `anchor_lexicon_hub` | SQLite WAL + `BEGIN IMMEDIATE` 乐观锁版本发布、灰度与回滚，联动失效下游缓存 | `POST /api/lexicon/publish` | `src/anchor_resin_query/anchor_lexicon_hub/` | `tests/test_anchor_lexicon_hub.py` |
| `mortar_receipt_log` | SHA-256 哈希链审计回执台账、`config_hash` 缓存与原子 `fsync` + `os.replace` 导出 | `GET /api/receipts` | `src/anchor_resin_query/mortar_receipt_log/` | `tests/test_mortar_receipt_log.py` |
| `anchor_recall_probe` | 离线 MRR、NDCG@k、Recall@k 与 PR-AUC 评测，显式输出空集与全负桶安全状态码 | `POST /api/probe/evaluate` | `src/anchor_resin_query/anchor_recall_probe/` | `tests/test_anchor_recall_probe.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 混排全角/BOM/零宽/Emoji 文本 | 规范化后字符索引和 UTF-8 字节偏移漂移，切片报错或截断多字节字符 | 构造规范化字符到原始字符区间的精确映射并预计算 UTF-8 累积字节偏移表 | `src/anchor_resin_query/anchor_term_lexer/service.py` | `tests/test_anchor_term_lexer.py::TestAnchorTermLexer::test_mixed_cjk_fullwidth_bom_emoji_span_fidelity` |
| 别名同义词图存在自环与多节点环 | 递归展开改写树死循环或栈溢出 | 迭代式 Tarjan SCC 强连通分量折叠成有向无环图，选高黏结强度代表元 | `src/anchor_resin_query/mortar_alias_tree/service.py` | `tests/test_mortar_alias_tree.py::TestMortarAliasTree::test_tarjan_scc_folds_self_and_multi_node_cycles` |
| 束搜索短串偏置、复读与弱黏结降级 | 倾向单字片段、循环复读或降级改写为低强度不饱和聚酯 | 长度惩罚归一化 + n-gram 重复屏蔽 + 黏结强度底线硬阻断 | `src/anchor_resin_query/mortar_alias_tree/service.py` | `tests/test_mortar_alias_tree.py::TestMortarAliasTree::test_beam_search_length_norm_no_repeat_and_blocks_weak_bond_downgrade` |
| 词典生效窗口跨时区重叠与端点归属 | 两版规则同时生效或临界时刻重复命中 | 统一换算 UTC epoch 并强制半开区间 `[start, end)`，检出精确重叠秒数 | `src/anchor_resin_query/wetbore_compat_gate/service.py` | `tests/test_wetbore_compat_gate.py::TestWetboreCompatGate::test_utc_half_open_windows_and_overlap_detection` |
| 极端排序 Logits 上下溢与 OOD 高置信误判 | `±500` 直接指数运算触发 `OverflowError` 或 `0/0`，分布外词给高置信度 | 平移极值 LogSumExp/Softmax（与 `Decimal` 对账）+ 温度缩放 + Helmholtz 自由能拒识 | `src/anchor_resin_query/resin_rank_cal/service.py` | `tests/test_resin_rank_cal.py::TestResinRankCal::test_shifted_logsumexp_softmax_extreme_500_matches_decimal` |
| 并发换版陈旧提交与下游陈旧缓存复用 | 过期版本号覆盖新版词典，或换版后改写树/校验门仍返回旧版缓存结果 | SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_version`，换版即时更新 `config_hash` 并广播失效三处缓存 | `src/anchor_resin_query/anchor_lexicon_hub/service.py` | `tests/test_anchor_lexicon_hub.py::TestAnchorLexiconHub::test_version_rollout_invalidates_downstream_caches_via_config_hash` |
| 导出路径不可写与离线评测空集除零 | 目标父路径非目录导致写入崩溃，空相关集或全负样本桶产生 `0/0` 异常 | 临时文件 `fsync` + `os.replace` 原子导出失败时清理残留并降级回传；评测模块返回明确状态码 | `src/anchor_resin_query/mortar_receipt_log/service.py` | `tests/test_mortar_receipt_log.py::TestMortarReceiptLog::test_unwritable_blocker_path_returns_degraded_outcome` |

## 4. 核心一致性与工程不变式
- **严格有向无环模块依赖**：8 个子包之间仅通过公开 `contracts.py` 与 `service.py` 衔接，依赖图严格无环，`anchor_lexicon_hub` 仅作为协调者向 `mortar_alias_tree`、`wetbore_compat_gate`、`mortar_receipt_log` 单向推送配置变更。
- **版本单调与配置指纹绑定**：SQLite WAL 台账内每次发布、灰度、回滚均校验单调递增版本号并计算确定性 `config_hash`；下游缓存键均显式包含 `config_hash`。
- **回执哈希链可验证与原子落盘**：每条查询回执以规范化 JSON 计算 SHA-256 并串联前序 `prev_hash`，导出阶段采用同目录临时文件 `flush + os.fsync + os.replace` 保证落盘原子性。

## 5. 当前范围与运行边界
- 全栈基于 Python 3.11 标准库离线运行，无第三方依赖与外部模型下载需求。
- 已知非目标范围：不包含多节点分布式 Raft 共识协议，单实例以内嵌 SQLite WAL 作为状态账本。
