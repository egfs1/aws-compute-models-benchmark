"""Decomposicao da latencia: leitura do ALB, ligacao da Lambda e as contas de cada trecho."""

import datetime as dt

import pytest

from bench import decomposition as dc

T0 = int(dt.datetime(2026, 11, 18, 8, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)


def _alb(created_ms, req="0.000", target="0.021", resp="0.001"):
    created = dt.datetime.fromtimestamp(created_ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    return (f'http 2026-11-18T08:00:00.000000Z app/ec2-FrontAlb-X/f36c 192.0.2.10:33602 10.0.1.84:8080 '
            f'{req} {target} {resp} 200 200 133 313 "GET http://alb:80/cpu?n=1 HTTP/1.1" "-" - - '
            f'arn:aws:elasticloadbalancing:us-east-1:000000000000:targetgroup/tg/eb06 "Root=1-6afa" "-" "-" 0 '
            f'{created} "forward" "-" "-" "10.0.1.84:8080" "200" "-" "-" TID_33 "-" "-" "-" 203.0.113.20 "-" "-"')


def _meta(model, test_id="t1", start=T0, end=T0 + 180_000, run="bateria/j1", client=(5.0, 4.0, 12.0)):
    return {"run_id": run, "window": "manha", "test_id": test_id, "target": {"model": model}, "load": "cpu-media",
            "rate": 10, "measure": {"recorded_start": {"epoch_ms": start}, "end": {"epoch_ms": end}},
            "wrk2": {"histogram_count": 4, "mean_ms": client[0],
                     "percentiles_ms": {"p50": client[1], "p99": client[2]}}}


def test_linha_do_alb():
    created, req, target, resp = dc.parse_alb_line(_alb(T0 + 1234))
    assert created == T0 + 1234 and (req, target, resp) == pytest.approx((0.0, 21.0, 1.0))
    assert dc.parse_alb_line(_alb(T0, target="-1")) is None
    assert dc.parse_alb_line("lixo") is None


def test_distribuicao():
    d = dc.Dist()
    for v in (1, 2, 3, 4, 100):
        d.add(v)
    assert d.stats() == {"mean": 22, "p50": 3, "p99": 100}
    assert dc.Dist().stats() == {"mean": None, "p50": None, "p99": None}


def test_alb_liga_cada_linha_ao_seu_teste():
    a, b = _meta("ec2", "a"), _meta("ec2", "b", start=T0 + 600_000, end=T0 + 780_000)
    index = dc.AlbIndex([b, a])
    for line in (_alb(T0 + 10), _alb(T0 + 20, target="0.041"), _alb(T0 + 700_000), _alb(T0 + 300_000),
                 _alb(T0 - 5), "lixo"):
        index.add_line(line)
    pa = index.parts[("bateria/j1", "a")]
    assert pa["backend"].n == 2 and pa["backend"].mean() == pytest.approx(31.0)
    assert pa["edge"].mean() == pytest.approx(32.0) and pa["gateway"].mean() == pytest.approx(1.0)
    assert index.parts[("bateria/j1", "b")]["edge"].n == 1
    assert index.outside == 2 and index.unparsed == 1


def test_arquivos_do_alb_que_importam():
    index = dc.AlbIndex([_meta("ec2", "a", start=T0, end=T0 + 180_000)])

    def key(t):
        return f"alb-logs/ec2/x/123_elasticloadbalancing_us-east-1_app.ec2_{t}Z_1.2.3.4_ab.log.gz"

    keys = [key("20261118T0745"), key("20261118T0755"), key("20261118T0805"), key("20261118T0815"),
            "alb-logs/ec2/ELBAccessLogTestFile"]
    # O teste vai de 08:00 a 08:03; com 10 min de folga para cada lado entram os arquivos de 07:55 e 08:05.
    assert index.files_needed(keys) == [key("20261118T0755"), key("20261118T0805")]


def test_lambda_liga_access_log_e_report():
    meta = _meta("lambda", client=(30.0, 28.0, 45.0))
    access = [{"_timestamp_ms": T0 + i, "responseLatency": str(25 + i), "integrationLatency": str(22 + i),
               "integrationRequestId": f"r{i}"} for i in range(4)]
    access.append({"_timestamp_ms": T0 + 200_000, "responseLatency": "99", "integrationLatency": "98",
                   "integrationRequestId": "fora"})
    reports = [{"requestId": f"r{i}", "durationMs": 10.0 + i} for i in range(4)]
    parts = dc.lambda_parts(meta, access, reports)
    row = dc.test_row(meta, parts)
    assert row["server_requests"] == 4 and row["coverage"] == 1.0
    assert row["edge_mean"] == pytest.approx(26.5) and row["gateway_mean"] == pytest.approx(3.0)
    assert row["platform_mean"] == pytest.approx(12.0) and row["code_mean"] == pytest.approx(11.5)
    # As medias somam: cliente = rede + entrada + plataforma + codigo.
    assert row["client_mean"] == pytest.approx(row["network_mean"] + row["gateway_mean"] + row["platform_mean"]
                                               + row["code_mean"])
    assert row["network_p50"] == pytest.approx(28.0 - 26.0)
    assert row["code_cpu_ms_pilot"] is None


def test_cenario_e_resumo():
    rows = []
    for i, cover in enumerate((4, 4, 3)):
        meta = _meta("ec2", f"t{i}", run=f"bateria/j{i}")
        index = dc.AlbIndex([meta])
        for k in range(cover):
            index.add_line(_alb(T0 + k, target=f"0.00{5 + i}"))
        rows.append(dc.test_row(meta, index.parts[(meta["run_id"], meta["test_id"])]))
    [s] = dc.aggregate(rows)
    assert s["n"] == 3 and s["backend_p50"] == 6.0 and s["coverage_min"] == 0.75
    assert s["code_cpu_ms_pilot"] == 5.77
    assert len(dc._coverage_warnings(rows)) == 1
    text = "\n".join(dc.summary_lines([s], rows, [], ["r"]))
    assert "| ec2 | 10 |" in text and "75,0%" in text
