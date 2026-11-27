"""本地设备服务的单元与 HTTP 往返测试，全部使用合成工装与读数。"""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

from bench import load_scene, make_server
from service.evaluate import View
from service.fold import fold, from_jsonable, to_jsonable
from service.policy import in_band, load_policy
from service.server import make_service_server
from service.store import BenchClient, Store

POLICY = load_policy()


def scene_view(as_of=None):
    return View(fold(load_scene()), POLICY, as_of=as_of)


class PolicyTest(unittest.TestCase):
    def test_band_boundaries(self):
        # 低档左闭右开、高档上端包含，45 只属于高档
        self.assertTrue(in_band(POLICY, "low", 20))
        self.assertFalse(in_band(POLICY, "low", 45))
        self.assertTrue(in_band(POLICY, "high", 45))
        self.assertTrue(in_band(POLICY, "high", 80))
        self.assertFalse(in_band(POLICY, "high", 81))

    def test_required_points_independent(self):
        self.assertEqual(POLICY["required_levels"]["low"], [25, 40])
        self.assertEqual(POLICY["required_levels"]["high"], [55, 70])


class QualificationTest(unittest.TestCase):
    def test_split_band_qualification(self):
        view = scene_view()
        h17 = view.evaluate_sensor("H-17")
        h20 = view.evaluate_sensor("H-20")
        # 参考仪收紧到 65 后：H-17 高档 70 点失去资质 -> 自动待复核
        self.assertEqual(h17["high"]["status"], "recheck_pending")
        self.assertEqual(h17["high"]["reason"], "evidence_invalid")
        self.assertEqual(h17["high"]["missing_or_failed_levels"], [70])
        # H-20 低档标准点全部落在 20-65 内，不受影响，继续可用
        self.assertEqual(h20["low"]["status"], "qualified")
        # 未实测的档位保持不合格，且不能借另一档插值
        self.assertEqual(h20["high"]["status"], "unqualified")
        self.assertEqual(h20["high"]["reason"], "no_coeff_claim")
        self.assertEqual(h17["low"]["status"], "unqualified")

    def test_scope_lists_specific_missing_levels(self):
        scope = scene_view().qualified_scope()
        self.assertIn({"sensor": "H-20", "band": "low",
                       "missing_or_failed_levels": []}, scope["usable"])
        pending = [item for item in scope["recheck_pending"]
                   if item["sensor"] == "H-17"][0]
        self.assertEqual(pending["missing_or_failed_levels"], [70])

    def test_cert_narrows_only_conditions_it_participated_in(self):
        level = next(item for item in scene_view().evaluate_band("H-17", "high")["levels"]
                     if item["level"] == 70)
        self.assertFalse(level["ok"])
        self.assertEqual(level["reason"], "reference_range_narrows")
        self.assertEqual(level["cert_rev"], 2)
        level55 = next(item for item in scene_view().evaluate_band("H-17", "high")["levels"]
                       if item["level"] == 55)
        self.assertTrue(level55["ok"])

    def test_ever_qualified_distinguished_from_never_qualified(self):
        # H-17 高档曾成立（rev1 覆盖 70），所以是待复核而不是直接不合格
        self.assertTrue(scene_view()._was_ever_qualified("H-17", "high"))
        self.assertFalse(scene_view()._was_ever_qualified("H-20", "high"))


class BitemporalTest(unittest.TestCase):
    def test_historical_view_reproduces_then_current_decision(self):
        # 到达序号 16：cert_change（seq17）尚未到达
        past = scene_view(as_of=16)
        self.assertEqual(past.evaluate_band("H-17", "high")["status"], "qualified")
        report16 = next(r for r in past.interpret_all() if r["report"]["seq"] == 16)
        self.assertEqual(report16["status"], "usable")
        self.assertEqual(report16["value"], 61)

    def test_late_sample_keeps_original_identity(self):
        # seq16 observed_at=53 属于旧安装期 h1a，arrived=98 不改变安装关系
        view = scene_view()
        install = view.install_for("H1", 53)
        self.assertEqual(install["install"], "h1a")
        report16 = next(r for r in view.interpret_all() if r["report"]["seq"] == 16)
        self.assertEqual(report16["report"]["install"], "h1a")
        self.assertEqual(report16["report"]["sensor"], "H-17")
        # 当前视图下因资格待复核而挂起，但工程值仍可按原系数给出
        self.assertEqual(report16["status"], "pending")
        self.assertEqual(report16["value"], 61)

    def test_receipt_freezes_interpretation(self):
        view = scene_view()
        confirmed = next(r for r in view.interpret_all() if r["report"]["seq"] == 7)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(confirmed["receipt"], "Q119")
        self.assertEqual(confirmed["frozen_at_arrive_seq"], 8)
        self.assertEqual(confirmed["basis"]["cert_revs"], [1])
        self.assertEqual(confirmed["value"], 57)

    def test_new_probe_sample_without_coeff_stays_pending(self):
        view = scene_view()
        report10 = next(r for r in view.interpret_all() if r["report"]["seq"] == 10)
        self.assertEqual(report10["status"], "pending")
        self.assertEqual(report10["reason"], "coeff_not_effective_at_arrival")
        self.assertIsNone(report10["value"])

    def test_duplicate_code_resolved_by_install_and_sensor(self):
        view = scene_view()
        # 同一 code c3 在两个安装期、两只探头上各有声称
        codes = {(c["install"], c["sensor"], c["code"]) for c in view.coeffs}
        self.assertEqual(codes, {("h1a", "H-17", "c3"), ("h1b", "H-20", "c3")})
        report15 = next(r for r in view.interpret_all() if r["report"]["seq"] == 15)
        self.assertEqual(report15["status"], "usable")
        self.assertEqual(report15["value"], 35.5)
        self.assertEqual(report15["basis"]["fit"]["offset"], 0.5)


class PointRuleTest(unittest.TestCase):
    def _state_with_run(self, reported, gain=1, offset=0.5, level=25):
        events = [
            {"kind": "cert", "unit": "REF-9", "rev": 1, "from": 0, "to": 500,
             "min": 20, "max": 80},
            {"kind": "fit", "sensor": "H-X", "code": "k1", "band": "low",
             "gain": gain, "offset": offset},
            {"kind": "cal_run", "sensor": "H-X", "reference": "REF-9",
             "level": level, "reported": reported, "at": 50},
            {"kind": "coeff", "port": "H2", "install": "h2a", "sensor": "H-X",
             "code": "k1", "band": "low", "at": 55},
        ]
        return View(fold(events, source="local"), POLICY)

    def test_tolerance_and_residual_both_enforced(self):
        # 公差 1.0 满足；残差 = |24.8*1+0.5-25|=0.3 满足
        ok = self._state_with_run(24.8)
        self.assertEqual(ok.evaluate_band("H-X", "low")["status"], "unqualified")
        # 只给了一个必要点，另一必要点 40 缺失 -> 仍不合格并指出缺口
        verdict = ok.evaluate_band("H-X", "low")
        self.assertEqual(verdict["missing_or_failed_levels"], [40])

    def test_point_tolerance_breach(self):
        bad = self._state_with_run(23.5)  # 偏差 1.5 > 1.0
        item = bad.evaluate_band("H-X", "low")["levels"][0]
        self.assertEqual(item["reason"], "point_tolerance_exceeded")

    def test_residual_breach(self):
        # reported=25 公差满足，但 offset=2 使残差 2 > 0.7
        bad = self._state_with_run(25, offset=2)
        item = bad.evaluate_band("H-X", "low")["levels"][0]
        self.assertEqual(item["reason"], "residual_exceeded")

    def test_value_outside_band_is_not_usable(self):
        # 两个必要点齐全、低档资格成立，但采样换算值 46 已越出 [20,45)
        events = [
            {"kind": "cert", "unit": "REF-9", "rev": 1, "from": 0, "to": 500,
             "min": 20, "max": 80},
            {"kind": "fit", "sensor": "H-Y", "code": "k2", "band": "low",
             "gain": 1, "offset": 0},
            {"kind": "cal_run", "sensor": "H-Y", "reference": "REF-9",
             "level": 25, "reported": 25, "at": 50},
            {"kind": "cal_run", "sensor": "H-Y", "reference": "REF-9",
             "level": 40, "reported": 40, "at": 51},
            {"kind": "coeff", "port": "H2", "install": "hy", "sensor": "H-Y",
             "code": "k2", "band": "low", "at": 55},
            {"kind": "install", "port": "H2", "install": "hy",
             "sensor": "H-Y", "at": 40},
            {"kind": "raw_report", "port": "H2", "install": "hy", "sensor": "H-Y",
             "code": "k2", "raw": 46, "observed_at": 60},
        ]
        view = View(fold(events, source="local"), POLICY)
        report = next(r for r in view.interpret_all()
                      if r["report"]["sensor"] == "H-Y")
        self.assertEqual(report["status"], "pending")
        self.assertEqual(report["reason"], "value_outside_qualified_band")
        self.assertEqual(report["value"], 46)


class HttpServiceTest(unittest.TestCase):
    def setUp(self):
        self.rows = load_scene()
        self.bench = make_server(self.rows, 0)
        threading.Thread(target=self.bench.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state.json")
        BenchClient(f"http://127.0.0.1:{self.bench.server_port}").sync_into(self.store)
        self.service = make_service_server(self.store, POLICY, port=0)
        threading.Thread(target=self.service.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.service.server_port}"

    def tearDown(self):
        self.service.shutdown()
        self.service.server_close()
        self.bench.shutdown()
        self.bench.server_close()
        self.tmp.cleanup()

    def _get(self, path):
        with urlopen(self.base + path, timeout=5) as reply:
            return json.load(reply)

    def _post(self, path, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = Request(self.base + path, data=data,
                          headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=5) as reply:
            return reply.status, json.load(reply)

    def test_sync_and_scope_endpoints(self):
        health = self._get("/health")
        self.assertEqual(health["cursor"], len(self.rows))
        scope = self._get("/scope")
        pending = [item for item in scope["recheck_pending"] if item["sensor"] == "H-17"]
        self.assertEqual(pending[0]["missing_or_failed_levels"], [70])

    def test_reports_endpoint_gives_reasons(self):
        reports = self._get("/reports")["reports"]
        by_seq = {item["report"]["seq"]: item for item in reports}
        self.assertEqual(by_seq[7]["status"], "confirmed")
        self.assertEqual(by_seq[10]["status"], "pending")
        self.assertEqual(by_seq[10]["reason"], "coeff_not_effective_at_arrival")
        self.assertEqual(by_seq[15]["status"], "usable")

    def test_manual_recheck_then_new_evidence_restores(self):
        # 人工把 H-20 低档标成待复核
        status, body = self._post("/maintenance/recheck", {
            "sensor": "H-20", "band": "low", "reason": "现场巡检发现接线松动"})
        self.assertEqual(status, 201)
        self.assertEqual(body["qualification"]["status"], "recheck_pending")
        # 重新做一套完整校准并登记新系数声称 -> 新依据恢复资格
        for event in (
            {"kind": "fit", "sensor": "H-20", "code": "c4", "band": "low",
             "gain": 1, "offset": 0.4},
            {"kind": "cal_run", "sensor": "H-20", "reference": "REF-2",
             "level": 25, "reported": 24.7, "at": 120},
            {"kind": "cal_run", "sensor": "H-20", "reference": "REF-2",
             "level": 40, "reported": 39.7, "at": 125},
            {"kind": "coeff", "port": "H1", "install": "h1b", "sensor": "H-20",
             "code": "c4", "band": "low", "at": 130},
        ):
            status, body = self._post("/ingest", event)
            self.assertEqual(status, 201, body)
        verdict = self._get("/sensors/H-20")["bands"]["low"]
        self.assertEqual(verdict["status"], "qualified")
        self.assertEqual(verdict["coeff"]["code"], "c4")

    def test_offline_cache_ingest_and_pending_reason(self):
        # 网关断网恢复后先补报安装期，再补缓存采样：身份可认但无系数 -> 待解释
        status, _ = self._post("/ingest", {
            "kind": "install", "port": "H2", "install": "h2a",
            "sensor": "H-31", "at": 135})
        self.assertEqual(status, 201)
        status, body = self._post("/ingest", {
            "kind": "raw_report", "port": "H2", "install": "h2a", "sensor": "H-31",
            "code": "c9", "raw": 44, "observed_at": 140})
        self.assertEqual(status, 201)
        self.assertEqual(body["interpretation"]["status"], "pending")
        self.assertEqual(body["interpretation"]["reason"], "no_coeff_claim")

    def test_timeline_replays_cert_narrowing(self):
        timeline = self._get("/reports/timeline")["timeline"]
        # 6 是 H-17 高档系数声称到达点，此时 rev1 仍覆盖 70；末点已含 rev2
        before = next(item for item in timeline if item["as_of"] == 6)
        after = timeline[-1]
        self.assertTrue(any(s["sensor"] == "H-17" and s["band"] == "high"
                            for s in before["scope"]["usable"]))
        self.assertTrue(any(s["sensor"] == "H-17" and s["band"] == "high"
                            for s in after["scope"]["recheck_pending"]))

    def test_persistence_roundtrip(self):
        path = Path(self.tmp.name) / "reload.json"
        store = Store(path)
        BenchClient(f"http://127.0.0.1:{self.bench.server_port}").sync_into(store)
        reloaded = Store(path)
        before = View(store.state, POLICY).qualified_scope()
        after = View(reloaded.state, POLICY).qualified_scope()
        self.assertEqual(before["usable"], after["usable"])
        self.assertEqual(before["recheck_pending"], after["recheck_pending"])

    def test_external_process_ingest_is_reloaded(self):
        # 模拟另一个进程（如断网缓存补录 CLI）直接写同一状态文件
        external = Store(Path(self.tmp.name) / "state.json")
        external.ingest({"kind": "install", "port": "H2", "install": "h2z",
                         "sensor": "H-90", "at": 200}, source="local")
        external.ingest({"kind": "raw_report", "port": "H2", "install": "h2z",
                         "sensor": "H-90", "code": "c1", "raw": 30,
                         "observed_at": 201}, source="local")
        # 服务进程持有旧内存状态，按文件 mtime 重载后应能读到新采样
        reports = self._get("/reports")["reports"]
        self.assertTrue(any(r["report"]["sensor"] == "H-90" for r in reports))

    def test_state_json_is_native_structure(self):
        payload = to_jsonable(self.store.state)
        self.assertIn("keys", payload["fits"])
        restored = from_jsonable(payload)
        self.assertEqual(restored["next_local_seq"], self.store.state["next_local_seq"])


if __name__ == "__main__":
    unittest.main()
