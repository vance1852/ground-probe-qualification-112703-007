# 设备资料

`devices.json` 记录端点和设备能力。`policy.json` 记录已约定的业务配置。`observations.ndjson` 是按回放顺序逐行保存的原始记录。每行有 `seq`、`device`、`kind`。从 1 开始的 `seq` 只标识回放顺序，独立于设备时间。`refs` 是原始记录间已知的引用，用来定位同批材料。

回放台只在回环地址侦听。`GET /devices` 读取设备表。`GET /events?after=0&limit=16` 取 `seq` 大于游标的接续记录，返回事件和新游标。`POST /commands` 接收含设备、动作与命令标识的 JSON 对象，字段为 `device`、`action`、`id`，其他字段随动作约定。它返回的是回放通道的收件凭据，设备物理动作由回放中的设备观测给出。接收任意命令不会改变记录。

参考资质 cert 是参考仪号、明确湿度范围和时间有效段。cert_change 可追溯修订已用资质，所指范围以 rev 生效的合同为准。cal_run 中 reference、sensor、level 与 reported 分别是参考仪、待校探头、标准点与探头读数。每个湿度档必要点和误差见 policy.json，标准条件和公差决定记录能否支持指定用途。fit 提供厂方建议系数，应用时须有可用的资格依据，转换定义为 raw × gain + offset，不存在跨未验证档位的承诺。
install 给出网关槽位的物理安装期，coeff 指在指定安装期与条件下声称使用哪一个建议系数，code 仅供现场引用。每条 raw_report 由网关报告其 install、sensor 及采样时间，迟到不改变安装关系。机柜对确认引用的结果保留 source_receipt 和所属时段。参考仪更正可使资格范围失效，但已确认的报告仍按当时合同解释。

## 本地设备服务补充约定

service 包在上述事件之外允许本地补录：fit、cal_run、coeff、raw_report、install 与 mark_recheck。mark_recheck 字段为 sensor、band、reason，把某探头某档已有资格人工置为待复核；之后到达的新 coeff 若依据齐全则恢复资格。本地事件没有回放 seq，统一以服务内到达序号 arrive_seq 标识，并带 _source 标记来源（bench/local/local-cache）。

资格状态：qualified（该档必要点依据齐全且无未处理待复核）、recheck_pending（曾成立后被参考仪更正掏空，或被人工标记）、unqualified（从未成立，如无 coeff 声称）。读数解释原因码包括 no_coeff_claim、coeff_not_effective_at_arrival、missing_fit、point_tolerance_exceeded、residual_exceeded、reference_cert_not_valid、reference_range_narrows、qualification_recheck_pending、value_outside_qualified_band、install_identity_mismatch。带 as_of 的查询只纳入到达序号不晚于该值的事件，用于复现采用当时的认定。
