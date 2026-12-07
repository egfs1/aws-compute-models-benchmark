"""Comando e leitura da saida do wrk2 (com --latency)."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field

from .config import Wrk2Settings

WRK2_BIN = "/usr/local/bin/wrk2"

_UNITS_MS = {"us": 1e-3, "ms": 1.0, "s": 1e3, "m": 60e3, "h": 3600e3}


def to_ms(text: str) -> float:
    m = re.fullmatch(r"([\d.]+)(us|ms|s|m|h)", text.strip())
    if not m:
        raise ValueError(f"valor de tempo do wrk2 nao reconhecido: {text!r}")
    return float(m.group(1)) * _UNITS_MS[m.group(2)]


def connections(rate: float, latency_ms: float, s: Wrk2Settings) -> int:
    """C = taxa x latencia x fator, entre os limites e nunca abaixo do numero de threads.

    O wrk2 precisa de C maior que taxa x latencia para manter a taxa. Poucas conexoes nas taxas baixas
    evitam que o aperto de mao TLS de cada conexao nova caia dentro da medicao.
    """
    c = math.ceil(rate * (latency_ms / 1000.0) * s.connections_factor)
    return max(s.threads, s.min_connections, min(s.max_connections, c))


def command(url: str, rate: int, duration_s: int, conns: int, threads: int, binary: str = WRK2_BIN,
            timeout_s: int = 30) -> list[str]:
    # --timeout: o padrao de 2 s conta como timeout toda conexao parada ha mais de 2 s, mesmo ociosa entre
    # requisicoes (o que acontece com muitas conexoes a taxa baixa). 30 s e o limite do API Gateway.
    return [
        binary,
        f"-t{min(threads, conns)}",
        f"-c{conns}",
        f"-d{duration_s}s",
        f"-R{rate}",
        f"--timeout",
        f"{timeout_s}s",
        "--latency",
        "-H",
        "Connection: keep-alive",
        url,
    ]


@dataclass
class Wrk2Result:
    requests: int
    duration_s: float
    requests_per_s: float
    percentiles_ms: dict[str, float]  # p50, p90, p95, p99, p99.9, max
    histogram_count: int | None
    mean_ms: float | None
    stdev_ms: float | None
    socket_errors: dict[str, int] = field(default_factory=dict)
    non_2xx: int = 0
    calibration_ms: list[float] = field(default_factory=list)
    spectrum: list[tuple[float, float, int]] = field(default_factory=list)  # (ms, percentil, contagem)

    @property
    def errors(self) -> int:
        return sum(self.socket_errors.values()) + self.non_2xx

    def to_dict(self, with_spectrum: bool = False) -> dict:
        d = asdict(self)
        if not with_spectrum:
            d.pop("spectrum")
        d["errors"] = self.errors
        return d


def _percentile(spectrum: list[tuple[float, float, int]], q: float) -> float:
    for value, pct, _ in spectrum:
        if pct >= q:
            return value
    return spectrum[-1][0]


def parse(output: str) -> Wrk2Result:
    m = re.search(r"(\d+) requests in ([\d.]+)(us|ms|s|m|h)", output)
    if not m:
        raise ValueError("saida do wrk2 sem a linha 'N requests in ...'")
    requests = int(m.group(1))
    duration_s = to_ms(m.group(2) + m.group(3)) / 1000.0

    rps = re.search(r"Requests/sec:\s+([\d.]+)", output)

    spectrum: list[tuple[float, float, int]] = []
    in_spectrum = False
    for line in output.splitlines():
        if "Detailed Percentile spectrum" in line:
            in_spectrum = True
            continue
        if in_spectrum:
            if line.startswith("#[") or line.startswith("---"):
                in_spectrum = False
                continue
            parts = line.split()
            if len(parts) == 4 and re.fullmatch(r"[\d.]+", parts[0]) and re.fullmatch(r"[\d.]+", parts[1]):
                spectrum.append((float(parts[0]), float(parts[1]), int(parts[2])))
    if not spectrum:
        raise ValueError("saida do wrk2 sem o espectro de percentis (rodou sem --latency?)")

    mean = re.search(r"#\[Mean\s*=\s*([\d.]+),\s*StdDeviation\s*=\s*([\d.]+)\]", output)
    total = re.search(r"#\[Max\s*=\s*([\d.]+),\s*Total count\s*=\s*(\d+)\]", output)
    socket = re.search(r"Socket errors: connect (\d+), read (\d+), write (\d+), timeout (\d+)", output)
    non2xx = re.search(r"Non-2xx or 3xx responses: (\d+)", output)

    percentiles = {
        "p50": _percentile(spectrum, 0.50),
        "p90": _percentile(spectrum, 0.90),
        "p95": _percentile(spectrum, 0.95),
        "p99": _percentile(spectrum, 0.99),
        "p99.9": _percentile(spectrum, 0.999),
        "max": float(total.group(1)) if total else spectrum[-1][0],
    }
    return Wrk2Result(
        requests=requests,
        duration_s=duration_s,
        requests_per_s=float(rps.group(1)) if rps else requests / duration_s,
        percentiles_ms=percentiles,
        histogram_count=int(total.group(2)) if total else None,
        mean_ms=float(mean.group(1)) if mean else None,
        stdev_ms=float(mean.group(2)) if mean else None,
        socket_errors=(
            dict(zip(("connect", "read", "write", "timeout"), map(int, socket.groups()))) if socket else {}
        ),
        non_2xx=int(non2xx.group(1)) if non2xx else 0,
        calibration_ms=[to_ms(x) for x in re.findall(r"Thread calibration: mean lat\.: ([\d.]+(?:us|ms|s|m))", output)],
        spectrum=spectrum,
    )
