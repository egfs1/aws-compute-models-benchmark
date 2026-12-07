from pathlib import Path

import pytest

from bench import wrk2
from bench.config import Wrk2Settings

# Saida sintetica no formato do wrk2 com --latency. O ensaio confere o parser contra uma saida real.
OK = (Path(__file__).parent / "data" / "wrk2-ok.txt").read_text(encoding="utf8")
S = Wrk2Settings(threads=4, connections_factor=4, min_connections=4, max_connections=1000, warmup_latency_ms=500)


def test_le_contagem_duracao_e_taxa():
    r = wrk2.parse(OK)
    assert r.requests == 1001
    assert r.duration_s == pytest.approx(20.0)
    assert r.requests_per_s == pytest.approx(50.05)
    assert r.histogram_count == 500


def test_percentis_pelo_espectro():
    p = wrk2.parse(OK).percentiles_ms
    assert p["p50"] == pytest.approx(14.623)
    assert p["p90"] == pytest.approx(18.303)
    assert p["p95"] == pytest.approx(21.007)
    assert p["p99"] == pytest.approx(29.871)
    assert p["max"] == pytest.approx(48.128)


def test_erros_de_socket_e_respostas_nao_2xx():
    r = wrk2.parse(OK)
    assert r.socket_errors == {"connect": 0, "read": 1, "write": 0, "timeout": 2}
    assert r.non_2xx == 3
    assert r.errors == 6


def test_calibracao_em_ms_mesmo_em_segundos():
    assert wrk2.parse(OK).calibration_ms == pytest.approx([14.512, 15.103, 13.870, 1020.0])


def test_sem_erros_quando_as_linhas_nao_aparecem():
    clean = "\n".join(l for l in OK.splitlines() if "Socket errors" not in l and "Non-2xx" not in l)
    r = wrk2.parse(clean)
    assert r.errors == 0 and r.socket_errors == {}


def test_saida_sem_espectro_e_recusada():
    with pytest.raises(ValueError, match="espectro"):
        wrk2.parse("  10 requests in 1.00s, 1KB read\nRequests/sec: 10.0\n")


def test_to_ms():
    assert wrk2.to_ms("850.00us") == pytest.approx(0.85)
    assert wrk2.to_ms("1.50s") == pytest.approx(1500)
    assert wrk2.to_ms("2.00m") == pytest.approx(120000)


@pytest.mark.parametrize(
    "rate,lat,expected",
    [
        (5, 100, 4),  # taxa baixa: o minimo (threads), nao 100 conexoes
        (50, 100, 20),  # 50 x 0,1 s x 4
        (200, 100, 80),
        (200, 2000, 1000),  # limitado pelo maximo
    ],
)
def test_conexoes(rate, lat, expected):
    assert wrk2.connections(rate, lat, S) == expected


def test_comando():
    cmd = wrk2.command("https://x/ping", 50, 190, 20, 4)
    assert cmd[:8] == ["/usr/local/bin/wrk2", "-t4", "-c20", "-d190s", "-R50", "--timeout", "30s", "--latency"]
    assert cmd[-1] == "https://x/ping"
    # threads nunca acima das conexoes
    assert wrk2.command("https://x", 5, 20, 2, 4)[1] == "-t2"
