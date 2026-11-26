# 设备资料

`devices.json` 记录端点和设备能力。`policy.json` 记录已约定的业务配置。`observations.ndjson` 是按回放顺序逐行保存的原始记录。每行有 `seq`、`device`、`kind`。从 1 开始的 `seq` 只标识回放顺序，独立于设备时间。`refs` 是原始记录间已知的引用，用来定位同批材料。

回放台只在回环地址侦听。`GET /devices` 读取设备表。`GET /events?after=0&limit=16` 取 `seq` 大于游标的接续记录，返回事件和新游标。`POST /commands` 接收含设备、动作与命令标识的 JSON 对象，字段为 `device`、`action`、`id`，其他字段随动作约定。它返回的是回放通道的收件凭据，设备物理动作由回放中的设备观测给出。接收任意命令不会改变记录。

参考资质 cert 是参考仪号、明确湿度范围和时间有效段。cert_change 可追溯修订已用资质，所指范围以 rev 生效的合同为准。cal_run 中 reference、sensor、level 与 reported 分别是参考仪、待校探头、标准点与探头读数。每个湿度档必要点和误差见 policy.json，标准条件和公差决定记录能否支持指定用途。fit 提供厂方建议系数，应用时须有可用的资格依据，转换定义为 raw × gain + offset，不存在跨未验证档位的承诺。
install 给出网关槽位的物理安装期，coeff 指在指定安装期与条件下声称使用哪一个建议系数，code 仅供现场引用。每条 raw_report 由网关报告其 install、sensor 及采样时间，迟到不改变安装关系。机柜对确认引用的结果保留 source_receipt 和所属时段。参考仪更正可使资格范围失效，但已确认的报告仍按当时合同解释。
