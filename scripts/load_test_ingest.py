#!/usr/bin/env python3
"""
BubuSentry Alert Storm Load Tester (Target: 500+ TPS ingestion stability verification).

Usage:
    python scripts/load_test_ingest.py \
        --url http://127.0.0.1:8000/api/v1/ingest/<integration_key>/ \
        --token <secret_token> \
        --total 2000 \
        --concurrency 40
"""
import argparse
import concurrent.futures
import json
import statistics
import time
from collections import Counter

import requests


def build_prometheus_payload(idx: int, unique_hosts: int) -> dict:
    host = f"prod-node-{(idx % unique_hosts) + 1:02d}"
    service = f"svc-{(idx % 8) + 1}"
    return {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": f"HighLatency_{idx % 5}",
                    "severity": "critical" if idx % 10 == 0 else "warning",
                    "instance": f"{host}:9100",
                    "service": service,
                    "env": "prod",
                },
                "annotations": {
                    "summary": f"[{service}] High latency detected on {host}",
                    "description": f"Synthetic storm event #{idx}",
                },
            }
        ],
    }


def main():
    parser = argparse.ArgumentParser(description="BubuSentry 500+ TPS Ingest Storm Load Tester")
    parser.add_argument("--url", required=True, help="Target /api/v1/ingest/<key>/ URL")
    parser.add_argument("--token", default="", help="X-BubuSentry-Token secret")
    parser.add_argument("--total", type=int, default=1000, help="Total webhook requests")
    parser.add_argument("--concurrency", type=int, default=32, help="Concurrent worker threads")
    parser.add_argument("--unique-hosts", type=int, default=20, help="Distinct hosts for dedup/grouping mix")
    args = parser.parse_args()

    headers = {"Content-Type": "application/json"}
    if args.token:
        headers["X-BubuSentry-Token"] = args.token

    session = requests.Session()
    adapter = requests.adapters.HTTPAdapter(
        pool_connections=args.concurrency,
        pool_maxsize=args.concurrency * 2,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)

    status_counts: Counter = Counter()
    latencies_ms: list[float] = []

    def send_one(idx: int):
        payload = json.dumps(build_prometheus_payload(idx, args.unique_hosts))
        t0 = time.perf_counter()
        try:
            resp = session.post(args.url, data=payload, headers=headers, timeout=10)
            elapsed = (time.perf_counter() - t0) * 1000
            return resp.status_code, elapsed
        except Exception:
            elapsed = (time.perf_counter() - t0) * 1000
            return 0, elapsed

    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for code, ms in pool.map(send_one, range(args.total)):
            status_counts[code] += 1
            latencies_ms.append(ms)
    total_sec = time.perf_counter() - started

    latencies_ms.sort()
    p50 = statistics.median(latencies_ms) if latencies_ms else 0.0
    p95 = latencies_ms[int(len(latencies_ms) * 0.95)] if latencies_ms else 0.0
    p99 = latencies_ms[int(len(latencies_ms) * 0.99)] if latencies_ms else 0.0
    tps = args.total / total_sec if total_sec > 0 else 0.0

    print("\n========== BubuSentry Ingest Storm Load Test ==========")
    print(f"Target URL      : {args.url}")
    print(f"Total Requests  : {args.total} (concurrency={args.concurrency})")
    print(f"Elapsed Time    : {total_sec:.2f}s")
    print(f"Throughput (TPS): {tps:.1f} req/s")
    print(f"Status Codes    : {dict(status_counts)}")
    print(f"Latency (ms)    : P50={p50:.1f}  P95={p95:.1f}  P99={p99:.1f}  Max={max(latencies_ms):.1f}")
    print("=====================================================\n")


if __name__ == "__main__":
    main()
