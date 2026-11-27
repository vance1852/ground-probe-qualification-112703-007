"""事件归并：把回放观测折叠为实体状态。

每条观测保留两类时间：
- at / observed_at / from-to：设备时间（业务时间），描述事情发生在何时；
- 到达序号 arrive_seq：服务接收顺序（系统时间），描述我们何时知道此事。

回放台的 seq 即回放到达顺序；本地补录事件在服务内继续编号。双时间轴查询
（evaluate.as_of_view）据此重现“采用当时”的认定。
"""

from collections import defaultdict

# 回放台已知的事件类型；其余类型按本地补录事件处理。
BENCH_KINDS = {
    "cert", "cert_change", "install", "fit", "cal_run", "coeff",
    "raw_report", "source_receipt",
}


def empty_state():
    return {
        "next_local_seq": 1,
        "cursor": 0,
        # 参考仪资质：unit -> [rev 记录]，rev 递增
        "certs": defaultdict(list),
        # 物理安装期：install id -> 安装记录
        "installs": {},
        # 厂方建议系数：(sensor, code, band) -> fit
        "fits": {},
        # 校准记录（一份记录对应探头、档位标准点与当时有效资质）
        "cal_runs": [],
        # 网关系数声称：按安装期归集
        "coeffs": [],
        # 现场原始采样
        "raw_reports": [],
        # 机柜确认收据
        "receipts": {},
        # 本地维护动作：mark_recheck 等
        "maintenance_actions": [],
        # 已纳入事件的到达序号集合，供去重
        "arrived": set(),
    }


def _normalise(event, arrive_seq, source):
    row = dict(event)
    row["_arrive_seq"] = arrive_seq
    row["_source"] = source
    return row


def apply_event(state, event, source="bench"):
    """把一条事件纳入状态，返回分配的到达序号。"""
    arrive_seq = state["next_local_seq"]
    row = _normalise(event, arrive_seq, source)
    kind = row["kind"]

    if kind in ("cert", "cert_change"):
        unit = row["unit"]
        prior = [cert["rev"] for cert in state["certs"][unit]]
        if row["rev"] in prior:
            raise ValueError(f"{unit} 的资质修订号 {row['rev']} 重复")
        if prior and row["rev"] != max(prior) + 1:
            raise ValueError(f"{unit} 的资质修订号须连续递增")
        state["certs"][unit].append(row)
    elif kind == "install":
        if row["install"] in state["installs"]:
            raise ValueError(f"安装期 {row['install']} 重复建立")
        state["installs"][row["install"]] = row
    elif kind == "fit":
        key = (row["sensor"], row["code"], row["band"])
        if key in state["fits"]:
            raise ValueError(f"建议系数 {key} 重复给出")
        state["fits"][key] = row
    elif kind == "cal_run":
        state["cal_runs"].append(row)
    elif kind == "coeff":
        state["coeffs"].append(row)
    elif kind == "raw_report":
        state["raw_reports"].append(row)
    elif kind == "source_receipt":
        if row["receipt"] in state["receipts"]:
            raise ValueError(f"收据 {row['receipt']} 重复")
        state["receipts"][row["receipt"]] = row
    elif kind == "mark_recheck":
        # 本地维护动作：把某探头某档的现有资格标记为待复核，须给出原因。
        if not row.get("reason"):
            raise ValueError("待复核动作必须给出原因")
        state["maintenance_actions"].append(row)
    else:
        raise ValueError(f"未知事件类型 {kind}")

    state["arrived"].add(arrive_seq)
    state["next_local_seq"] += 1
    if source == "bench":
        state["cursor"] = max(state["cursor"], event["seq"])
    return arrive_seq


def fold(events, source="bench"):
    """便捷入口：从事件列表构建状态。"""
    state = empty_state()
    for event in events:
        apply_event(state, event, source)
    return state


def to_jsonable(state):
    """状态序列化（defaultdict 与元组键转为 JSON 安全结构）。"""
    payload = {key: value for key, value in state.items() if key != "arrived"}
    payload["certs"] = {unit: rows for unit, rows in state["certs"].items()}
    payload["fits"] = {"keys": [list(key) for key in state["fits"]],
                       "values": list(state["fits"].values())}
    payload["_arrived"] = sorted(state["arrived"])
    return payload


def from_jsonable(payload):
    """状态反序列化。"""
    state = empty_state()
    state["next_local_seq"] = payload["next_local_seq"]
    state["cursor"] = payload["cursor"]
    state["certs"] = defaultdict(list,
                                 {unit: list(rows) for unit, rows in payload["certs"].items()})
    state["installs"] = dict(payload["installs"])
    fits_payload = payload["fits"]
    if isinstance(fits_payload, dict) and "keys" in fits_payload:
        state["fits"] = {tuple(key): value
                         for key, value in zip(fits_payload["keys"], fits_payload["values"])}
    else:  # 兼容可能存在的旧布局
        state["fits"] = {tuple(key): value for key, value in fits_payload.items()}
    state["cal_runs"] = list(payload["cal_runs"])
    state["coeffs"] = list(payload["coeffs"])
    state["raw_reports"] = list(payload["raw_reports"])
    state["receipts"] = dict(payload["receipts"])
    state["maintenance_actions"] = list(payload["maintenance_actions"])
    state["arrived"] = set(payload.get("_arrived", []))
    return state
