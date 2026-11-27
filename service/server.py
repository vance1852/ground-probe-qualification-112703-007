"""本地设备服务的 HTTP 接口。

对保养员与现场系统暴露：
- GET  /health、/sync、/sensors、/sensors/{id}、/scope、/reports、
        /reports/timeline、/installs、/certs
- POST /ingest（断网缓存补录原始采样或本地校准事件）
- POST /maintenance/recheck（把旧资格标成待复核）
所有缺资格的读数都给出具体 reason，而不是静默丢弃。
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from .evaluate import View
from .policy import load_policy
from .store import BenchClient, Store

LOCAL_INGEST_KINDS = {
    "fit", "cal_run", "coeff", "raw_report", "install", "mark_recheck",
}


def make_service_server(store, policy, bench=None, port=0):
    lock = Lock()

    def view(as_of=None):
        return View(store.state, policy, as_of=as_of)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, contents):
            data = json.dumps(contents, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_body(self):
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 65536:
                return None
            try:
                body = json.loads(self.rfile.read(length))
            except json.JSONDecodeError:
                return None
            return body if isinstance(body, dict) else None

        # ---- GET ----------------------------------------------------

        def do_GET(self):
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            try:
                as_of = self._as_of(query)
            except ValueError:
                self._send(400, {"error": "as_of 不是有效到达序号"})
                return

            with lock:
                store.reload_if_changed()
                if path == "/health":
                    self._send(200, {"status": "ok",
                                     "cursor": store.state["cursor"],
                                     "events": store.state["next_local_seq"] - 1})
                elif path == "/sync":
                    if bench is None:
                        self._send(400, {"error": "未配置回放台地址"})
                        return
                    added = bench.sync_into(store)
                    self._send(200, {"added": added, "cursor": store.state["cursor"]})
                elif path == "/scope":
                    self._send(200, view(as_of).qualified_scope())
                elif path == "/sensors":
                    result = {sensor: view(as_of).evaluate_sensor(sensor)
                              for sensor in view(as_of)._known_sensors()}
                    self._send(200, {"sensors": result})
                elif path.startswith("/sensors/"):
                    self._sensor_detail(path, as_of)
                elif path == "/reports":
                    self._send(200, {"reports": view(as_of).interpret_all()})
                elif path == "/reports/timeline":
                    self._send(200, {"timeline": self._timeline()})
                elif path == "/installs":
                    self._send(200, {"installs": view(as_of).installs})
                elif path == "/certs":
                    self._send(200, {"certs": view(as_of).certs})
                else:
                    self._send(404, {"error": "路径不存在"})

        def _sensor_detail(self, path, as_of):
            sensor = path.rsplit("/", 1)[-1]
            current = view(as_of)
            if sensor not in current._known_sensors():
                self._send(404, {"error": f"未知探头 {sensor}"})
                return
            self._send(200, {"sensor": sensor,
                             "bands": current.evaluate_sensor(sensor)})

        def _timeline(self):
            """每个关键到达点重放一次，展示资格随追溯更正变化的全过程。"""
            points = sorted({1, max(1, store.state["next_local_seq"] - 1)} |
                            {row["_arrive_seq"] for row in store.state["coeffs"]} |
                            {row["_arrive_seq"] for group in store.state["certs"].values()
                             for row in group} |
                            {row["_arrive_seq"] for row in store.state["maintenance_actions"]})
            timeline = []
            for point in points:
                snapshot = View(store.state, policy, as_of=point)
                timeline.append({"as_of": point, "scope": snapshot.qualified_scope()})
            return timeline

        @staticmethod
        def _as_of(query):
            if "as_of" not in query:
                return None
            value = int(query["as_of"][0])
            if value < 0:
                raise ValueError
            return value

        # ---- POST ---------------------------------------------------

        def do_POST(self):
            path = urlsplit(self.path).path
            body = self._read_body()
            if body is None:
                self._send(400, {"error": "请求体不是合法 JSON 对象"})
                return
            with lock:
                store.reload_if_changed()
                if path == "/ingest":
                    self._ingest(body)
                elif path == "/maintenance/recheck":
                    self._mark_recheck(body)
                else:
                    self._send(404, {"error": "路径不存在"})

        def _ingest(self, body):
            kind = body.get("kind")
            if kind not in LOCAL_INGEST_KINDS:
                self._send(400, {"error": f"不支持的本地事件类型 {kind}"})
                return
            required = {
                "fit": ("sensor", "code", "band", "gain", "offset"),
                "cal_run": ("sensor", "reference", "level", "reported", "at"),
                "coeff": ("port", "install", "sensor", "code", "band", "at"),
                "raw_report": ("port", "install", "sensor", "raw", "observed_at"),
                "install": ("port", "install", "sensor", "at"),
                "mark_recheck": ("sensor", "band", "reason"),
            }[kind]
            missing = [field for field in required if field not in body]
            if missing:
                self._send(400, {"error": f"缺少字段 {missing}"})
                return
            event = dict(body)
            event.setdefault("code", None)
            try:
                arrive_seq = store.ingest(event, source="local")
            except (ValueError, KeyError) as exc:
                self._send(409, {"error": str(exc)})
                return
            impact = self._ingest_impact(kind, event, arrive_seq)
            self._send(201, {"accepted": True, "arrive_seq": arrive_seq, **impact})

        def _ingest_impact(self, kind, event, arrive_seq):
            if kind == "mark_recheck":
                verdict = view().evaluate_band(event["sensor"], event["band"])
                return {"qualification": verdict}
            if kind == "raw_report":
                report = next(row for row in store.state["raw_reports"]
                              if row["_arrive_seq"] == arrive_seq)
                return {"interpretation": view().interpret(report)}
            if kind in ("fit", "cal_run", "coeff"):
                sensor = event["sensor"]
                return {"bands": view().evaluate_sensor(sensor)}
            return {}

        def _mark_recheck(self, body):
            event = {"kind": "mark_recheck",
                     "sensor": body.get("sensor"),
                     "band": body.get("band"),
                     "reason": body.get("reason")}
            if not event["sensor"] or not event["band"] or not event["reason"]:
                self._send(400, {"error": "sensor、band、reason 均为必填"})
                return
            if event["band"] not in policy["bands"]:
                self._send(400, {"error": f"未知湿度档 {event['band']}"})
                return
            try:
                arrive_seq = store.ingest(event, source="local")
            except ValueError as exc:
                self._send(409, {"error": str(exc)})
                return
            verdict = view().evaluate_band(event["sensor"], event["band"])
            self._send(201, {"accepted": True, "arrive_seq": arrive_seq,
                             "qualification": verdict})

        def log_message(self, fmt, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
