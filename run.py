"""Collect once, export local node files and exit by default."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import signal
import threading

from pipeline import Pipeline, RoundError


def main() -> int:
    parser = argparse.ArgumentParser(description="公开节点采集、测活、导出文件，默认完成一轮后退出")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.example.json"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="运行一轮后退出（默认行为）")
    mode.add_argument("--serve", action="store_true", help="可选：常驻并提供本机 HTTP 订阅")
    parser.add_argument("--rounds", type=int, help="运行轮数；只有 --serve 可使用 0 持续更新")
    parser.add_argument("--interval", type=float, help="多轮之间间隔秒数，默认按配置")
    parser.add_argument("--max-candidates", type=int, help="本轮最多送检的公网候选数")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    settings = json.loads(args.config.resolve().read_text(encoding="utf8"))
    interval = args.interval if args.interval is not None else float(settings.get("interval_seconds", 3600))
    rounds = args.rounds if args.rounds is not None else (0 if args.serve else 1)
    if interval < 0 or rounds < 0 or (rounds == 0 and not args.serve):
        parser.error("interval/rounds must be non-negative; rounds=0 requires --serve")
    if args.once and rounds != 1:
        parser.error("--once requires exactly one round")
    if args.max_candidates is not None:
        if args.max_candidates < 1:
            parser.error("max-candidates must be positive")
        settings["max_candidates"] = args.max_candidates
    stopped = threading.Event()

    def stop(signum, frame):
        stopped.set()
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop)
    try:
        with Pipeline(root, settings, serve=args.serve) as pipeline:
            if args.serve:
                print(json.dumps({"event": "listening", "subscription_url": pipeline.url}, ensure_ascii=False), flush=True)
            else:
                print(json.dumps({"event": "started", "mode": "collect_export_exit"}), flush=True)
            count = 0
            last_failed = False
            while not stopped.is_set():
                result = pipeline.run_round()
                count += 1
                print(json.dumps(result, ensure_ascii=False), flush=True)
                last_failed = result.get("state") != "ready"
                if last_failed and not args.serve:
                    return 1
                if rounds and count >= rounds:
                    break
                stopped.wait(interval)
            if last_failed:
                return 1
    except KeyboardInterrupt:
        print(json.dumps({"state": "cancelled"}), flush=True)
        return 130
    except Exception as exc:
        # Raw upstream exception text may include source URLs or credentials.
        code = str(exc) if isinstance(exc, RoundError) else type(exc).__name__
        print(json.dumps({"state": "failed", "error": code}), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
