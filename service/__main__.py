"""本地设备服务命令行入口。

示例：
  python3 -m service --bench http://127.0.0.1:8765 --state data/state.json --listen 8790
  python3 -m service --sync-once --bench http://127.0.0.1:8765
  python3 -m service --ingest data/offline_cache.ndjson
"""

import argparse
import json
from pathlib import Path

from .policy import load_policy
from .server import make_service_server
from .store import BenchClient, Store


def parse_args():
    cli = argparse.ArgumentParser(description="可换探头分段校准本地设备服务")
    cli.add_argument("--bench", default="http://127.0.0.1:8765",
                     help="回放台地址（默认 %(default)s）")
    cli.add_argument("--state", default="data/service_state.json",
                     help="状态文件路径（默认 %(default)s）")
    cli.add_argument("--policy", default=None, help="自定义 policy.json")
    cli.add_argument("--listen", type=int, help="本机侦听端口；不给则不启动 HTTP")
    cli.add_argument("--sync-once", action="store_true",
                     help="从回放台接续同步一次后退出")
    cli.add_argument("--ingest", type=Path,
                     help="把断网缓存的 NDJSON 事件补录进服务后退出")
    return cli.parse_args()


def main():
    args = parse_args()
    policy = load_policy(args.policy)
    store = Store(args.state)
    bench = BenchClient(args.bench)

    if args.sync_once:
        added = bench.sync_into(store)
        print(f"同步 {added} 条观测，游标 {store.state['cursor']}")
        return

    if args.ingest:
        added = 0
        with args.ingest.open(encoding="utf-8") as source:
            for line in source:
                if not line.strip():
                    continue
                store.ingest(json.loads(line), source="local-cache")
                added += 1
        print(f"补录 {added} 条缓存事件")
        return

    if args.listen is None:
        print("未指定 --listen，仅完成状态初始化。用 --sync-once 同步或 --listen 启动服务。")
        return

    with make_service_server(store, policy, bench=bench, port=args.listen) as server:
        print(f"本地设备服务监听 127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
