# 岩土化学锚栓植筋胶查询纠错与固化词典换版 规格契约

## 1. 输入数据与规范化契约
- **字符与字节偏移映射 (`anchor_term_lexer`)**：
  - 原始输入 `raw_query` 允许包含 UTF-8 BOM (`\ufeff`)、零宽字符 (`\u200b`..`\u200d`, `\u2060`, `\u00ad`)、全角 ASCII、组合变音符及四字节 Emoji。
  - 每个输出 `LexToken` 必须满足双侧切片不变量：
    $$\text{raw\_query}[c_{\text{start}} : c_{\text{end}}] = \text{decode}_{\text{UTF-8}}(\text{raw\_bytes}[b_{\text{start}} : b_{\text{end}}]) = \text{raw\_text}$$
- **物理规格归一化 (`cure_temp_norm`)**：
  - 化学锚栓规格：`M8..M36`（映射钻孔直径 $d_0$、最小锚固深度 $h_{\text{ef}}$ 与 C30 基线设计拉拔力 $N_{\text{Rd}}$）；钢筋直径：`8..36 mm`。
  - 温度区间：$T \in [-10.0, +40.0]\,^\circ\text{C}$，支持 `°C / ℃ / °F / ℉ / 零下 / 负` 表达式；超出区间标记 `TEMP_OUT_OF_RANGE` 并提供边界插值。
  - 胶凝时间 $t_{\text{gel}}(T)$ 与完全固化时间 $t_{\text{cure}}(T)$ 采用相邻标定温度点之间的分段线性插值计算。
  - 拉拔力统一换算至 $\text{kN}$ 与名义黏结应力 $\tau = \frac{F_{\text{N}}}{\pi \cdot d \cdot h_{\text{ef}}}\ (\text{MPa})$。

## 2. 图改写、兼容性窗口与数值校准公式
- **别名图 Tarjan SCC 拆环与受限束搜索 (`mortar_alias_tree`)**：
  - 对有向别名图 $G=(V,E)$ 执行迭代式 Tarjan SCC 算法；强连通分量 $C$ 合并为单一规范代表元（优先取最高 $\text{bond\_mpa}$，其次标准词匹配，再按字典序稳定排序）。
  - 束搜索路径长度惩罚归一化评分：
    $$S_{\text{norm}}(p) = \frac{\sum_{e \in p} \log P(e)}{\left(\frac{5 + |p|}{6}\right)^{\alpha}}, \quad \alpha = 0.7$$
  - 当起始词属于结构级胶种（$\text{bond\_mpa} \ge 18.0$）时，禁止向 `UNSATURATED_POLYESTER` 或低于 $18.0\,\text{MPa}$ 的目标节点跳转，并记录 `BLOCKED_POLYESTER_DOWNGRADE` / `BLOCKED_LOW_BOND_DOWNGRADE`。
- **UTC 半开窗口与潮湿孔门禁 (`wetbore_compat_gate`)**：
  - 生效窗口采用严格半开区间 $[t_{\text{start}}, t_{\text{end}})$，满足 $t_{\text{start}} \le t_{\text{query}} < t_{\text{end}}$；相邻窗口 $t_{\text{end},A} = t_{\text{start},B}$ 不构成重叠冲突。
  - 两个窗口发生重叠当且仅当 $\max(t_{\text{start},A}, t_{\text{start},B}) < \min(t_{\text{end},A}, t_{\text{end},B})$。
  - 积水孔 (`flooded`) 仅允许通过 `allows_flooded_hole = true` 的环氧乙烯基酯体系；潮湿孔 (`wet`) 阻断不饱和聚酯；顶孔倒挂 (`overhead`) 阻断非触变低粘度胶。
- **平移 LogSumExp/Softmax 与自由能拒识 (`resin_rank_cal`)**：
  - 给定候选 Logits $z = (z_1, \dots, z_K)$ 与温度 $T > 0$，令 $z' = z / T$、$m = \max_i z'_i$：
    $$\text{LogSumExp}(z') = m + \ln \sum_{i=1}^{K} \exp(z'_i - m), \quad p_i = \frac{\exp(z'_i - m)}{\sum_{j=1}^{K} \exp(z'_j - m)}$$
  - 数值误差容限：在 $z_i \in [-500, +500]$ 极端尺度下，相对 80 位精度 `Decimal` 参考实现的最大绝对误差 $|p_i - p_i^{(\text{Decimal})}| < 10^{-9}$，概率和 $|\sum_i p_i - 1| < 10^{-12}$。
  - Helmholtz 自由能：$F(z) = -T \cdot \text{LogSumExp}(z / T)$。当 $F(z) > \tau_{\text{energy}}$ 或 $\max_i p_i < p_{\min}$ 时触发显式 OOD 拒识。

## 3. 版本持久化、哈希链与离线评测状态码
- **乐观锁与缓存失效 (`anchor_lexicon_hub`)**：
  - 每次 `publish` / `canary` / `rollback` 在 SQLite WAL `BEGIN IMMEDIATE` 事务内校验 `expected_version == actual_version`；失配即回滚并抛出 `STALE_VERSION_CONFLICT`。
  - 成功提交后计算规范化载荷 SHA-256 作为 `config_hash`，并即时失效 `mortar_alias_tree`、`wetbore_compat_gate`、`mortar_receipt_log` 三处缓存。
- **哈希链回执 (`mortar_receipt_log`)**：
  - 第 $n$ 条回执摘要 $h_n = \text{SHA256}(\text{canonical\_json}(r_n))$，其中 $r_n.\text{prev\_hash} = h_{n-1}$，$h_0 = 0^{64}$。
- **离线评测安全状态码 (`anchor_recall_probe`)**：
  - `OK`：正常计算 MRR、NDCG@k、Recall@k 与 PR-AUC。
  - `EMPTY_RELEVANT_SET`：单条查询相关集为空，指标安全置 `0.0` 且不计入有效均值分母。
  - `EMPTY_PREDICTIONS`：模型预测列表为空，指标安全置 `0.0`。
  - `ALL_NEGATIVE_BUCKET`：整桶样本均无正例时返回 `ALL_NEGATIVE_BUCKET`，避免 `0/0` 异常与虚高指标。
