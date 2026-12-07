"""Figuras: so as contas sem matplotlib (numeros e marcas dos eixos); o desenho roda pelo uv no make figures."""

from bench import figures as fg


def test_numero_com_virgula_sem_zeros_sobrando():
    assert fg.num(0.5) == "0,5"
    assert fg.num(1.25) == "1,25"
    assert fg.num(20) == "20"
    assert fg.num(13.52, 1) == "13,5"
    assert fg.num(1000) == "1.000"
    assert fg.num(1769) == "1.769"


def test_marcas_do_eixo_logaritmico():
    assert fg.ticks_for([3, 40]) == [2, 5, 10, 20, 50]
    # Mais de duas ordens de grandeza: so potencias de 10.
    assert fg.ticks_for([1, 2000]) == [1, 10, 100, 1000]


def test_afastamento_das_series_na_taxa():
    xs = [fg._dodge(50, i, 4) for i in range(4)]
    assert xs == sorted(xs) and xs[0] < 50 < xs[-1]


def test_diagrama_tem_os_quatro_modelos_na_ordem():
    assert tuple(m for m, _, _ in fg.ARCHITECTURE) == fg.MODELS
    assert [entry for _, entry, _ in fg.ARCHITECTURE] == ["API Gateway", "API Gateway", "ALB", "ALB"]
