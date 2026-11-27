"""服务状态的 JSON 持久化与回放台客户端。"""

import json
import tempfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from .fold import apply_event, empty_state, from_jsonable, to_jsonable


class Store:
    """单文件原子写状态存储；网关断网期间的补录也落在同一事件流里。"""

    def __init__(self, path):
        self.path = Path(path)
        self._fingerprint = None
        if self.path.exists():
            self.reload()
        else:
            self.state = empty_state()
            self.flush()

    def _file_fingerprint(self):
        stat = self.path.stat()
        # mtime 在部分文件系统上是秒级粒度，同秒改写需靠 inode/大小区分
        return stat.st_mtime_ns, stat.st_ino, stat.st_size

    def reload(self):
        """从磁盘重新装载状态（多个进程共用同一状态文件时的协调点）。"""
        with self.path.open(encoding="utf-8") as source:
            self.state = from_jsonable(json.load(source))
        self._fingerprint = self._file_fingerprint()

    def reload_if_changed(self):
        if self.path.exists() and self._file_fingerprint() != self._fingerprint:
            self.reload()
            return True
        return False

    def flush(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(to_jsonable(self.state), ensure_ascii=False, indent=2)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8",
                                         dir=self.path.parent, delete=False) as tmp:
            tmp.write(payload)
            tmp_path = Path(tmp.name)
        tmp_path.replace(self.path)
        self._fingerprint = self._file_fingerprint()

    def ingest(self, event, source):
        seq = apply_event(self.state, event, source)
        self.flush()
        return seq


class BenchClient:
    """回放台只读拉取 + 命令通道（命令不改变回放记录）。"""

    def __init__(self, base_url, timeout=5):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _get(self, url):
        with urlopen(url, timeout=self.timeout) as reply:
            return json.load(reply)

    def devices(self):
        return self._get(f"{self.base_url}/devices")

    def pull(self, after, limit=100):
        return self._get(f"{self.base_url}/events?after={after}&limit={limit}")

    def sync_into(self, store, max_pages=1000):
        """从游标位置接续拉取并纳入存储，返回本次新增条数。"""
        added = 0
        for _ in range(max_pages):
            page = self.pull(store.state["cursor"])
            events = page["events"]
            if not events:
                break
            for event in events:
                apply_event(store.state, event, source="bench")
                added += 1
            store.state["cursor"] = page["cursor"]
            if len(events) < 100:
                break
        if added:
            store.flush()
        return added

    def send_command(self, device, action, command_id, extra=None):
        body = {"device": device, "action": action, "id": command_id}
        if extra:
            body.update(extra)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = Request(f"{self.base_url}/commands", data=data,
                          headers={"Content-Type": "application/json"},
                          method="POST")
        try:
            with urlopen(request, timeout=self.timeout) as reply:
                return json.load(reply)
        except URLError as exc:  # 断网：调用方据此转入缓存/待解释处理
            return {"id": command_id, "device": device, "error": f"unreachable: {exc}"}
