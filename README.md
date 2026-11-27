# 可换探头的分段校准与现场投用

回放目录使用本地合成设备和事件。约定见 [设备资料](protocol.md)，其中说明实体、事件以及如何解释相应的现场观测。

需要 Python 3.11 标准库。运行 `python3 bench.py` 查看设备与观测数量，运行 `python3 -m unittest discover -s tests -v` 核验资料关联和本地 HTTP 往返。用 `python3 bench.py --listen 8765` 启动回放台，终止进程即可关停。可用 `--scene` 指定同格式的另一份回放。

## 本地设备服务（service 包）

`service/` 在回放台之上实现保养间本地设备服务：核定可更换探头能用于哪些湿度条件，
管理校准资格的建立、待复核与重新投用，并向现场系统给出可用读数或缺资格的具体原因。
全部使用合成工装与读数，不需要真实传感器。

### 启动与联调

```bash
python3 bench.py --listen 8765           # 回放台（校准工装/参考仪/网关事件）
python3 -m service --bench http://127.0.0.1:8765 \
    --state data/service_state.json --listen 8790
```

其他入口：`--sync-once` 接续同步一次；`--ingest cache.ndjson` 补录断网缓存；
不给 `--listen` 仅初始化状态文件。状态按 JSON 原子写持久化，多个进程共用同一
状态文件时，服务在每个请求前按文件指纹（mtime_ns/inode/大小）自动重载。

### 判定规则（policy.json）

- 湿度档分段独立：低档 `[20,45)`、高档 `[45,80]`（高端点包含），45 只属于高档。
- 每档必要标准点必须逐点实测（低 25/40、高 55/70），未测档位/标准点不能靠插值扩大。
- 标准点双重误差：探头读数公差 `|reported-level| ≤ tolerance_rh`，套系数后残差
  `|reported×gain+offset-level| ≤ max_residual`，两者都满足该点才算有依据。
- 参考仪资质按校准发生时间取当时有效 rev；追溯更正只使它实际参与且不再覆盖的
  标准点失效，其他独立区间照常使用。
- 资格按 (探头, 档) 分别成立；一个档缺依据不停用其他档已认可的测量依据。
  曾成立而被更正掏空的档进入 `recheck_pending`，并列出尚缺哪个标准点；从未成立
  的档为 `unqualified`。

### 双时间轴与身份

- 每条事件同时保留设备时间（at/observed_at）和到达序号（系统时间）。
  `?as_of=<到达序号>` 可重现“采用当时”的认定；已开 `source_receipt` 的确认结果
  按确认当时合同冻结，不随后续参考仪更正改变。
- 系数代号 `code` 可能在多只探头间重复，读数身份按 `(安装期 install, 探头 sensor,
  code)` 三元组认定；迟到样本不改变物理安装关系，仍可在老时段查到。
- 采样到达时尚无生效系数声称的读数保持 `pending`（原因 `coeff_not_effective_at_arrival`），
  不提前套用新系数。

### HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 游标与已纳入事件数 |
| GET | `/sync` | 从回放台接续拉取事件 |
| GET | `/scope` | 当前可用范围与待复核清单（含缺失标准点） |
| GET | `/sensors`、`/sensors/{id}` | 探头各档资格详情 |
| GET | `/reports` | 全部原始采样的解释（confirmed/usable/pending/unresolved + reason） |
| GET | `/reports/timeline` | 资格随到达顺序变化的重放时间线 |
| GET | `/installs`、`/certs` | 安装期与参考仪资质现状 |
| POST | `/ingest` | 补录本地 fit/cal_run/coeff/raw_report/install 事件，返回资格影响或读数解释 |
| POST | `/maintenance/recheck` | 把某探头某档旧资格人工标成待复核（须给原因） |

读数状态：`confirmed`（收据冻结）、`usable`（可投用，附工程值与依据）、
`pending`（缺系数/缺资格/超档，附具体原因）、`unresolved`（安装身份无法认定）。
