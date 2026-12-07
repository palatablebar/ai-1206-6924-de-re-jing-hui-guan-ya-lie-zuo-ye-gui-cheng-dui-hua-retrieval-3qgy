# `geothermal_well_rag` 工程规格与数据契约

## 1. 物理量与单位归一化规范

| 物理维度 | 支持输入单位 | 标准基准单位 | 换算公式 | 数值容限 |
|---|---|---|---|---|
| 井口/破裂压力 | `MPa`, `kPa`, `bar`, `psi` | `MPa` | `1 kPa = 0.001 MPa`; `1 bar = 0.1 MPa`; `1 psi = 0.00689476 MPa` | `atol = 1e-4 MPa` |
| 地层/注入温度 | `℃`, `°C`, `C`, `℉`, `°F`, `K` | `degC` | `degC = (degF - 32) * 5 / 9`; `degC = K - 273.15` | `atol = 1e-3 degC` |
| 回灌/压裂排量 | `m³/h`, `m3/h`, `L/s`, `L/min`, `bpm` | `m3/h` | `1 L/s = 3.6 m3/h`; `1 L/min = 0.06 m3/h`; `1 bpm = 9.5392 m3/h` | `atol = 1e-3 m3/h` |

## 2. 多轮词法偏移契约

- 输入文本支持全角 ASCII、零宽控制符（`\ufeff`, `\u200b`, `\u200c`, `\u200d`, `\u2060`）、Unicode 组合音标及多字节 Emoji。
- 每个输出 `LexerToken` 与 `NormalizedQuantity` 必须携带半开区间 `[char_start, char_end)` 与 `[byte_start, byte_end)`，并满足恒等切片约束：
  `raw[char_start:char_end] == raw.encode("utf-8")[byte_start:byte_end].decode("utf-8")`。

## 3. 井区 ACL 与 UTC 半开有效期契约

- 操作员凭证 `OperatorPrincipal` 包含：`operator_id`, `allowed_zones`, `clearance_level` (`1..4`), `certified_ops`。
- 规程条文生效窗口严格遵循 UTC 半开区间 `[effective_start_utc, effective_end_utc)`：
  - 若 `query_utc < effective_start_utc`：判定 `WINDOW_NOT_YET_EFFECTIVE`。
  - 若 `query_utc >= effective_end_utc`：判定 `WINDOW_EXPIRED_BOUNDARY`。
- 同一 `(sop_family, well_zone, clause_slot)` 若存在重叠半开区间，必须显式上报 `IntervalOverlapConflict`。

## 4. 修订链 DAG 与作废阻断契约

- 修订图允许任意边序输入，先执行 Tarjan SCC 识别全部强连通分量。
- 存在环路时，严格模式直接返回环路径（如 `CL-A -> CL-B -> CL-A`）；缩点模式将环路折叠为单一确定性规范节点并输出拓扑排序。
- 凡状态为 `REVOKED`、`DEPRECATED` 或被活动新版 `supersedes` 覆盖为 `SUPERSEDED` 的条文，必须进入阻断名单并从下游检索候选集中彻底剔除。

## 5. RRF 融合、自由能拒答与数值校准容限

- RRF 融合公式：
  $$S_{\text{RRF}}(d) = \frac{w_{\text{bm25}}}{k_{\text{rrf}} + \text{rank}_{\text{bm25}}(d)} + \frac{w_{\text{vec}}}{k_{\text{rrf}} + \text{rank}_{\text{vec}}(d)}$$
  保证任意正倍数缩放单路原始分值不改变 RRF 排序。
- 温度缩放与 Helmholtz 自由能（局部极值 $m = \max_i z_i / T$ 平移防溢出）：
  $$\text{LSE}(z/T) = m + \ln \sum_i \exp\left(\frac{z_i}{T} - m\right), \quad E(z) = -T \cdot \text{LSE}(z/T)$$
  相对 `decimal.Decimal` 高精度参考实现绝对误差 `< 1e-6`；当 $E(z) > \tau_{\text{ood}}$ 或最高校准概率低于最小支撑门限时触发域外拒答 `ABSTAIN_OOD`。

## 6. SQLite WAL 乐观锁与离线评测契约

- `geo_edition_vault` 所有写事务采用 `BEGIN IMMEDIATE` 锁，校验 `expected_version == active_version` 后递增 `version_num` 并刷新 `config_hash`。
- `well_rag_eval` 对空相关集返回 `EMPTY_RELEVANT_SET`（不计入 Recall@K 除数）、空预测返回 `EMPTY_PREDICTIONS`、全负桶返回 `ALL_NEGATIVE_BUCKET`，杜绝 `0/0` 异常。

## 7. 多轮工况继承与签发复核契约

- **工况核对单**：每次签发的核对单（`grounding.working_condition`、台账 `payload.working_condition`）必须写明此次采用的工况：井号、井区、工序、泵压/井温/排量，逐字段标注来源（`explicit` / `inherited` / `reset` / `missing`）、来源轮次与衰减权重。
- **追问沿用**：追问省略的条件按"最近一轮优先"沿用前文，衰减权重为 `carry_decay^depth`；井温等物理量沿用后同时进入工况向量坐标与加权 BM25 检索词（权重 `< 0.5` 的衰减词不计入 `matched_terms`）。
- **换工序裁决**：同井换工序（当前轮显式工序与前文工序集合不相交）判定为 `PROCEDURE_SWITCH`：井级条件（井号、井区、井温）继续沿用；工序级条件（泵压、排量）重置为 `reset` 且不得进入召回与越限告警；旧工序关键词与旧工况数值键从衰减检索词中剔除。显式换井（`WELL_SWITCH`）时全部条件与历史检索词重置。
- **废止问询免告警**：问询模式为 `HISTORICAL_REVOKED`（含废止/作废/旧版等关键词且无作业请求措辞）时，引用的旧数值仅作历史引文，不触发 `PRESSURE/TEMP/FLOW_EXCEEDS_LIMIT` 越限告警，并记录 `HISTORICAL_REVOKED_LIMIT_INQUIRY` 说明；一旦出现作业请求措辞即回到普通模式，告警恢复。
- **签发前复核**：召回与台账签发之间若发生并发发布/作废/回滚（`config_hash` 变化），旧版召回结果立即失效并在新版本中重算，重试上限 `max_issuance_attempts`；耗尽则签发 `ABSTAIN_EDITION_MUTATED` 零引用核对单。失效的召回与引用记入 `stale_recalls` 审计，任何情况下核对单不得引用已撤下条款。
