> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# Geothermal Well RAG (`geothermal_well_rag`)

地热井回灌压裂作业规程对话检索与井区权限版本失效引擎（Python 3.11 纯标准库实现）。

## 核心能力

- **多轮压裂/井温追问解析 (`frac_dialog_lexer`)**：全半角、零宽字符、单位（`MPa/bar/psi/kPa`、`℃/℉/K`、`m³/h/L/s/L/min/bpm`）归一化，维护精确原始字符 `[char_start, char_end)` 与 UTF-8 字节 `[byte_start, byte_end)` 偏移映射，支持多轮指代继承。
- **工况继承与换工序裁决**：追问省略的井号/井区/工序/井温按轮次衰减沿用并写入核对单工况栏；同井换工序时仅沿用井级条件、重置工序级泵压排量与旧工序检索词，换井全部重置。
- **井区 ACL 前置裁剪 (`wellzone_acl_pruner`)**：在检索召回前按操作员井区白名单、密级等级、作业资质及严格半开 UTC 有效期 `[start, end)` 进行裁剪，检出同井区重叠失效/生效窗口冲突。
- **修订链消环与作废阻断 (`injection_rev_resolver`)**：通过 Tarjan 强连通分量缩点消环构建规程修订 DAG，彻底屏蔽 `REVOKED` / `SUPERSEDED` 的旧版压裂压力与排量参数条文。
- **尺度不变多路融合 (`well_clause_fuser`)**：BM25 规程词项检索与地热工况向量余弦经 RRF（Reciprocal Rank Fusion）尺度不变融合，叠加 IPS 曝光位置纠偏，并支持衰减历史检索词加权。
- **逐句引文核验与 OOD 拒答 (`thermal_ground_check`)**：极值平移 LogSumExp + 温度缩放概率校准 + Helmholtz 自由能域外拒答，逐句核验压力/温度/排量数值与有效规程条文一致；废止限压问询引用的旧数值豁免越限告警。
- **规程版本库与跨模块失效 (`geo_edition_vault`)**：基于 SQLite WAL `BEGIN IMMEDIATE` 事务乐观锁执行发布、作废与回滚，生成新 `config_hash` 并同步广播失效下游三模块缓存；核对单签发前复核版本，并发作废即失效重算，杜绝引用撤下条款。
- **防篡改核对单台账 (`frac_cite_ledger`)**：SHA-256 哈希链审计台账与 `os.replace` 原子 JSON 导出。
- **离线评测与防除零保护 (`well_rag_eval`)**：输出 Recall@K、引文核验率、越权与作废泄漏计数，安全区分空相关集、空预测集与全负桶。

## 快速运行

```bash
# 运行全部单元测试（零第三方依赖）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行标准演练与脏数据退化演练
PYTHONPATH=src python3 -m geothermal_well_rag.cli demo
PYTHONPATH=src python3 -m geothermal_well_rag.cli degraded

# 启动 HTTP 服务（默认端口 8000，容器映射 19424:8000）
PYTHONPATH=src python3 -m geothermal_well_rag.api_server --host 0.0.0.0 --port 8000
```

## HTTP 接口清单

- `GET /healthz`：服务健康检查与当前激活规程版本、配置指纹
- `GET /routes`：可用 HTTP 路由清单
- `GET /api/editions/current`：查询当前规程版本及配置指纹
- `POST /api/editions/publish`：乐观锁发布新规程版本并广播缓存失效
- `POST /api/editions/revoke`：作废指定压裂规程条文并推进版本
- `POST /api/editions/rollback`：回滚至目标历史规程版本
- `POST /api/rag/query`：执行多轮地热压裂作业规程检索与核对单生成
- `POST /api/acl/check`：校验操作员对指定井区与 UTC 时刻的条文可见性
- `GET /api/ledger/receipts`：查询核对单 SHA-256 审计记录
- `POST /api/ledger/verify`：核验整条哈希链完整性
- `POST /api/ledger/export`：原子写入导出台账 JSON 文件
- `POST /api/eval/run`：运行离线检索与零泄漏评测
