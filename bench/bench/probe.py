"""Requisicoes avulsas (checagem antes de cada teste) e CPU do gerador durante a medicao."""

from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HEADERS = ("x-env-id", "x-cold-start", "x-init-type", "x-handler-ms", "x-model")


def get(url: str, timeout_s: float = 30.0) -> dict:
    """Uma requisicao em conexao nova; devolve status, corpo, cabecalhos x-* e latencia."""
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout_s) as res:
            body = res.read().decode("utf8", "replace")
            status = res.status
            headers = {h: res.headers.get(h) for h in HEADERS}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf8", "replace")
        status = e.code
        headers = {h: e.headers.get(h) for h in HEADERS}
    except (urllib.error.URLError, TimeoutError) as e:
        return {"url": url, "status": None, "error": str(e), "latency_ms": (time.perf_counter() - t0) * 1000}
    return {
        "url": url,
        "status": status,
        "body": body[:500],
        "headers": headers,
        "latency_ms": round((time.perf_counter() - t0) * 1000, 3),
    }


def _read_cpu() -> tuple[int, int] | None:
    """(ocioso, total) em jiffies, de /proc/stat. None fora do Linux."""
    stat = Path("/proc/stat")
    if not stat.exists():
        return None
    fields = [int(x) for x in stat.read_text().splitlines()[0].split()[1:]]
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)  # idle + iowait
    return idle, sum(fields)


class CpuSampler:
    """Amostra a CPU do gerador a cada segundo enquanto o wrk2 mede."""

    def __init__(self, interval_s: float = 1.0):
        self.interval_s = interval_s
        self.samples: list[float] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        prev = _read_cpu()
        if prev is None:
            return
        while not self._stop.wait(self.interval_s):
            cur = _read_cpu()
            d_idle, d_total = cur[0] - prev[0], cur[1] - prev[1]
            if d_total > 0:
                self.samples.append(round(1 - d_idle / d_total, 4))
            prev = cur

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()

    def summary(self) -> dict:
        if not self.samples:
            return {"available": False}
        s = sorted(self.samples)
        return {
            "available": True,
            "mean": round(sum(s) / len(s), 4),
            "max": s[-1],
            "p95": s[min(len(s) - 1, int(0.95 * len(s)))],
            "samples": self.samples,
        }
