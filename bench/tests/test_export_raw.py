"""Exportacao dos dados brutos: as trocas, o gzip e a varredura do que sobrou."""

import gzip

import pytest

from bench import export_raw as ex

PAIRS = ex.pairs_for("123456789012", ["203.0.113.7"], ["fulano@exemplo.org"])


def test_troca_conta_ip_e_texto_extra():
    data = b'{"arn": "arn:aws:lambda:us-east-1:123456789012:function:x", "ip": "203.0.113.7", "mail": "fulano@exemplo.org"}'
    counts = {}
    clean = ex.scrub(data, PAIRS, counts)
    assert b"123456789012" not in clean and b"203.0.113.7" not in clean and b"fulano" not in clean
    assert b"000000000000" in clean and b"192.0.2.10" in clean
    assert counts == {"000000000000": 1, "192.0.2.10": 1, "<removido>": 1}


def test_gz_volta_comprimido_e_limpo(tmp_path):
    src = tmp_path / "in" / "results" / "a.jsonl.gz"
    src.parent.mkdir(parents=True)
    src.write_bytes(gzip.compress(b"conta 123456789012\n"))
    rep = ex.export_tree(tmp_path / "in", tmp_path / "out", PAIRS, log=lambda *_: None)
    out = gzip.decompress((tmp_path / "out" / "results" / "a.jsonl.gz").read_bytes())
    assert out == b"conta 000000000000\n" and rep.files == 1 and not rep.leftovers


def test_varredura_acha_chave_e_email():
    found = ex.leftovers(b"AKIAABCDEFGHIJKLMNOP outro@dominio.com ok@example.com", PAIRS)
    assert "chave de acesso" in found and any("outro@dominio.com" in f for f in found)


def test_binario_com_valor_sensivel_para(tmp_path):
    src = tmp_path / "in" / "results" / "x.parquet"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"\x00123456789012\x00")
    with pytest.raises(SystemExit):
        ex.export_tree(tmp_path / "in", tmp_path / "out", PAIRS, log=lambda *_: None)


def test_caminho_com_a_conta_tambem_e_trocado(tmp_path):
    src = tmp_path / "in" / "alb-logs" / "AWSLogs" / "123456789012" / "123456789012_elb.log.gz"
    src.parent.mkdir(parents=True)
    src.write_bytes(gzip.compress(b"x"))
    ex.export_tree(tmp_path / "in", tmp_path / "out", PAIRS, log=lambda *_: None)
    out = [p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file()]
    assert out == ["alb-logs/AWSLogs/000000000000/000000000000_elb.log.gz"]


def test_outros_ips_ganham_enderecos_de_documentacao_distintos():
    pairs = ex.pairs_for("123456789012", ["203.0.113.7"], [], ["198.18.0.5", "198.18.0.6"])
    clean = ex.scrub(b"203.0.113.7 198.18.0.5 198.18.0.6", pairs)
    assert clean == b"192.0.2.10 198.51.100.1 198.51.100.2"
