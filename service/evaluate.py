"""资格核定与现场读数解释。

核心约定：
- 资格按 (探头, 湿度档) 分别核定，档间互不影响；一个档缺依据不会停用
  其他档已经成立的使用范围。
- 每个档的全部必要点都要有合格校准记录支撑，未实测的档位/标准点不能
  靠插值扩大。
- 参考仪追溯更正只影响它实际参与的那段条件（覆盖到的标准点）。
- 视图按到达序号（系统时间）截断，可重现“采用当时”的认定；已开收据的
  确认结果按当时合同冻结，不随后续更正改变。
"""

from . import policy as policy_mod


class View:
    """截至某个到达序号的系统认知视图。"""

    def __init__(self, state, policy, as_of=None):
        self.state = state
        self.policy = policy
        self.as_of = state["next_local_seq"] - 1 if as_of is None else as_of
        self.certs = self._cut([row for rows in state["certs"].values() for row in rows])
        self.installs = self._cut(list(state["installs"].values()))
        self.fits = {key: row for key, row in state["fits"].items()
                     if row["_arrive_seq"] <= self.as_of}
        self.cal_runs = self._cut(state["cal_runs"])
        self.coeffs = self._cut(state["coeffs"])
        self.raw_reports = self._cut(state["raw_reports"])
        self.receipts = {key: row for key, row in state["receipts"].items()
                         if row["_arrive_seq"] <= self.as_of}
        self.actions = self._cut(state["maintenance_actions"])

    def _cut(self, rows):
        return [row for row in rows if row["_arrive_seq"] <= self.as_of]

    # ---- 参考仪资质 -------------------------------------------------

    def active_cert(self, unit, at_time):
        """校准时点 at_time 上参考仪 unit 的有效资质（取最高 rev）。

        只采用该时点之前已经到达的修订；无有效资质返回 None。
        追溯修订（cert_change）与首版结构一致，按 rev 取最高即按合同最新版。
        """
        candidates = [
            row for row in self.certs
            if row["unit"] == unit and row["from"] <= at_time <= row["to"]
        ]
        return max(candidates, key=lambda row: row["rev"], default=None)

    def cert_covers(self, cert, level):
        return cert is not None and cert["min"] <= level <= cert["max"]

    # ---- 安装期 -----------------------------------------------------

    def install_for(self, port, observed_at):
        """按端口与采样时间定位物理安装期；找不到返回 None。"""
        rows = sorted((row for row in self.installs if row["port"] == port),
                      key=lambda row: row["at"])
        active = None
        for row in rows:
            if row["at"] <= observed_at:
                active = row
            else:
                break
        return active

    # ---- 分段资格 ---------------------------------------------------

    def evaluate_band(self, sensor, band):
        """核定一只探头在某个湿度档的资格，返回结构化结论。"""
        required = self.policy["required_levels"][band]
        coeff = self._effective_coeff(sensor, band)
        fit = self._fit_for_coeff(sensor, band, coeff)

        levels = []
        for level in required:
            levels.append(self._level_evidence(sensor, band, level, fit))
        all_points_ok = all(item["ok"] for item in levels)

        ever_qualified = self._was_ever_qualified(sensor, band)
        recheck = self._latest_recheck(sensor, band)
        newer_claim = coeff is not None and (
            recheck is None or coeff["_arrive_seq"] > recheck["_arrive_seq"])

        if coeff is None:
            status = "unqualified"
            reason = "no_coeff_claim"
        elif not all_points_ok:
            # 曾经成立、现在依据被更正掏空 -> 自动待复核；从未成立 -> 不合格
            status = "recheck_pending" if ever_qualified else "unqualified"
            reason = "evidence_invalid"
        elif recheck is not None and not newer_claim:
            status = "recheck_pending"
            reason = "manual_recheck"
        else:
            status = "qualified"
            reason = None

        missing = [item["level"] for item in levels if not item["ok"]]
        return {
            "sensor": sensor,
            "band": band,
            "status": status,
            "reason": reason,
            "required_levels": required,
            "missing_or_failed_levels": missing,
            "levels": levels,
            "coeff": None if coeff is None else self._coeff_ref(coeff),
            "fit": None if fit is None else self._fit_ref(fit),
        }

    def evaluate_sensor(self, sensor):
        """一只探头在全部湿度档上的资格（档间独立判断）。"""
        return {band: self.evaluate_band(sensor, band)
                for band in self.policy["bands"]}

    def qualified_scope(self):
        """当前仍可实际使用的 (探头, 档) 范围与待复核清单。"""
        sensors = self._known_sensors()
        results = {}
        for sensor in sensors:
            results[sensor] = self.evaluate_sensor(sensor)
        usable, pending = [], []
        for sensor, bands in results.items():
            for band, verdict in bands.items():
                entry = {"sensor": sensor, "band": band,
                         "missing_or_failed_levels": verdict["missing_or_failed_levels"]}
                if verdict["status"] == "qualified":
                    usable.append(entry)
                elif verdict["status"] == "recheck_pending":
                    pending.append({**entry, "reason": verdict["reason"]})
        return {"usable": usable, "recheck_pending": pending, "detail": results}

    def _effective_coeff(self, sensor, band):
        """该探头该档当前生效的网关系数声称（同安装期同代号取最新）。"""
        rows = [row for row in self.coeffs
                if row["sensor"] == sensor and row["band"] == band]
        if not rows:
            return None
        return max(rows, key=lambda row: row["_arrive_seq"])

    def _fit_for_coeff(self, sensor, band, coeff):
        if coeff is None:
            return None
        return self.fits.get((sensor, coeff["code"], band))

    def _level_evidence(self, sensor, band, level, fit):
        """单个必要标准点的依据核查。"""
        run = next((row for row in self.cal_runs
                    if row["sensor"] == sensor and row["level"] == level), None)
        run_id = None if run is None else run["_arrive_seq"]
        if run is None:
            return {"level": level, "ok": False, "reason": "missing_cal_run",
                    "cal_run": None, "cert_rev": None}
        if policy_mod.band_of_level(self.policy, level) != band:
            return {"level": level, "ok": False, "reason": "level_band_mismatch",
                    "cal_run": run_id, "cert_rev": None}
        tolerance_ok, residual_ok, deviation, residual = policy_mod.point_errors(
            self.policy, level, run["reported"], fit)
        if not tolerance_ok:
            return {"level": level, "ok": False, "reason": "point_tolerance_exceeded",
                    "deviation": deviation,
                    "cal_run": run_id, "cert_rev": None}
        if fit is None:
            return {"level": level, "ok": False, "reason": "missing_fit",
                    "cal_run": run_id, "cert_rev": None}
        if not residual_ok:
            return {"level": level, "ok": False, "reason": "residual_exceeded",
                    "residual": residual,
                    "cal_run": run_id, "cert_rev": None}
        cert = self.active_cert(run["reference"], run["at"])
        if cert is None:
            return {"level": level, "ok": False, "reason": "reference_cert_not_valid",
                    "cal_run": run_id, "cert_rev": None}
        if not self.cert_covers(cert, level):
            return {"level": level, "ok": False, "reason": "reference_range_narrows",
                    "cal_run": run_id, "cert_rev": cert["rev"],
                    "cert_range": [cert["min"], cert["max"]]}
        return {"level": level, "ok": True, "reason": None,
                "deviation": deviation, "residual": residual,
                "cal_run": run_id, "cert_rev": cert["rev"]}

    def _was_ever_qualified(self, sensor, band):
        """历史上该探头该档是否曾在某个视图下成立过资格。

        在各系数声称到达点上直接核查纯依据（不经过状态判定，避免递归），
        这样参考仪收紧后仍能区分“待复核”与“从未合格”。
        """
        checkpoints = sorted({row["_arrive_seq"] for row in self.state["coeffs"]
                              if row["sensor"] == sensor and row["band"] == band})
        for point in checkpoints:
            past = View(self.state, self.policy, as_of=point)
            coeff = past._effective_coeff(sensor, band)
            if coeff is None:
                continue
            fit = past._fit_for_coeff(sensor, band, coeff)
            if past._evidence_ok(sensor, band, fit):
                return True
        return False

    def _evidence_ok(self, sensor, band, fit):
        """该档全部必要点的校准依据当前是否成立（不含人工待复核状态）。"""
        return all(self._level_evidence(sensor, band, level, fit)["ok"]
                   for level in self.policy["required_levels"][band])

    def _latest_recheck(self, sensor, band):
        rows = [row for row in self.actions
                if row.get("sensor") == sensor and row.get("band") == band]
        return max(rows, key=lambda row: row["_arrive_seq"], default=None)

    def _known_sensors(self):
        sensors = set()
        for key in self.fits:
            sensors.add(key[0])
        for row in self.cal_runs + self.coeffs + self.raw_reports:
            sensors.add(row["sensor"])
        return sorted(sensors)

    @staticmethod
    def _coeff_ref(row):
        return {"install": row["install"], "sensor": row["sensor"],
                "code": row["code"], "band": row["band"], "at": row["at"],
                "arrive_seq": row["_arrive_seq"]}

    @staticmethod
    def _fit_ref(row):
        return {"sensor": row["sensor"], "code": row["code"], "band": row["band"],
                "gain": row["gain"], "offset": row["offset"]}

    # ---- 现场读数解释 ----------------------------------------------

    def interpret(self, report):
        """解释一条网关原始采样，返回状态、工程值与具体原因。

        状态：
        - confirmed：机柜已开收据，按确认当时合同冻结；
        - usable：当前可依据生效资格换算使用；
        - pending：缺身份/缺系数/缺资格/超出适用档，留待解释；
        - unresolved：安装关系无法认定。
        """
        observed_at = report["observed_at"]
        install = self.install_for(report["port"], observed_at)
        if install is None or install["install"] != report.get("install") \
                or install["sensor"] != report.get("sensor"):
            return {"status": "unresolved", "reason": "install_identity_mismatch",
                    "report": self._report_ref(report), "value": None,
                    "basis": None}

        coeff = next((row for row in self.coeffs
                      if row["install"] == report["install"]
                      and row["sensor"] == report["sensor"]
                      and row["code"] == report.get("code")), None)
        if coeff is None:
            return {"status": "pending", "reason": "no_coeff_claim",
                    "report": self._report_ref(report), "value": None,
                    "basis": None}
        if coeff["_arrive_seq"] > report["_arrive_seq"]:
            # 采样到达时系数声称尚未生效：新探头实采但无对应系数的情形
            return {"status": "pending", "reason": "coeff_not_effective_at_arrival",
                    "report": self._report_ref(report), "value": None,
                    "basis": self._coeff_ref(coeff)}

        fit = self.fits.get((report["sensor"], coeff["code"], coeff["band"]))
        if fit is None:
            return {"status": "pending", "reason": "missing_fit",
                    "report": self._report_ref(report), "value": None,
                    "basis": self._coeff_ref(coeff)}

        verdict = self.evaluate_band(report["sensor"], coeff["band"])
        value = policy_mod.convert(fit, report["raw"])
        basis = {"coeff": self._coeff_ref(coeff), "fit": self._fit_ref(fit),
                 "qualification": verdict["status"],
                 "cert_revs": sorted({item["cert_rev"] for item in verdict["levels"]
                                      if item.get("cert_rev") is not None})}

        if verdict["status"] != "qualified":
            return {"status": "pending",
                    "reason": f"qualification_{verdict['status']}",
                    "report": self._report_ref(report), "value": value,
                    "basis": basis,
                    "missing_or_failed_levels": verdict["missing_or_failed_levels"]}
        if not policy_mod.in_band(self.policy, coeff["band"], value):
            return {"status": "pending", "reason": "value_outside_qualified_band",
                    "report": self._report_ref(report), "value": value,
                    "basis": basis}
        return {"status": "usable", "reason": None,
                "report": self._report_ref(report), "value": value, "basis": basis}

    def interpret_all(self):
        """解释视图内全部原始采样；收据确认的结果按当时合同冻结。"""
        output = []
        for report in self.raw_reports:
            frozen = self._frozen_receipt(report)
            if frozen is not None:
                output.append(frozen)
            else:
                output.append(self.interpret(report))
        return output

    def _frozen_receipt(self, report):
        refs = report.get("refs", [])
        receipt = next((row for row in self.receipts.values()
                        if any(ref == report.get("seq") for ref in row.get("refs", []))),
                       None)
        if receipt is None:
            return None
        # 在收据开立方的视图上重新解释，重现采用当时的认定。
        at_view = View(self.state, self.policy, as_of=receipt["_arrive_seq"])
        past_report = next(row for row in at_view.raw_reports
                           if row["_arrive_seq"] == report["_arrive_seq"])
        verdict = at_view.interpret(past_report)
        verdict["status"] = "confirmed"
        verdict["frozen_at_arrive_seq"] = receipt["_arrive_seq"]
        verdict["receipt"] = receipt["receipt"]
        verdict["report"] = self._report_ref(report)
        return verdict

    @staticmethod
    def _report_ref(row):
        return {"arrive_seq": row["_arrive_seq"], "seq": row.get("seq"),
                "port": row["port"], "install": row["install"],
                "sensor": row["sensor"], "code": row.get("code"),
                "raw": row["raw"], "observed_at": row["observed_at"],
                "arrived": row.get("arrived")}
