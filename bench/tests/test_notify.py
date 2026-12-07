"""Aviso de fim de janela pelo topico de alertas."""

from bench import notify

WINDOWS = [{"name": "manha", "start": "05:00"}, {"name": "tarde", "start": "12:00"}, {"name": "noite", "start": "19:00"}]
SUMMARY = {
    "run_id": "piloto-memoria/2026-11-16-manha", "profile": "piloto-memoria", "window": "manha",
    "started": {"iso": "2026-11-16T08:00:00.000+00:00"}, "finished": {"iso": "2026-11-16T13:52:00.000+00:00"},
    "tests": 90, "valid": 88, "retried": 2, "valid_after_retry": 1, "failed_blocks": {},
    "invalid": [{"test_id": "007-lambda-256-cpu-pesada-200rps", "problems": ["taxa 197"]},
                {"test_id": "042-lambda-128-ping-5rps", "problems": ["erros 3"]},
                {"test_id": "007-lambda-256-cpu-pesada-200rps", "problems": ["taxa obtida de 197,50 req/s"]}],
    "invalid_final": [{"test_id": "007-lambda-256-cpu-pesada-200rps", "problems": ["taxa obtida de 197,50 req/s"]}],
}


class FakeCloud:
    results_bucket = "bucket"

    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def output(self, stack, key):
        assert (stack, key) == ("loadgen", "AlertTopicArn")
        return "arn:aws:sns:us-east-1:1:topic"

    def client(self, name):
        assert name == "sns"
        cloud = self

        class Sns:
            def publish(self, **kw):
                if cloud.fail:
                    raise RuntimeError("AuthorizationError")
                cloud.sent.append(kw)

        return Sns()


def test_janela_com_invalidos_explica_o_que_houve_e_o_que_fazer():
    subject, message = notify.summary_message(SUMMARY, "bucket", WINDOWS)
    assert subject == "[ATENÇÃO] Piloto de memória, janela manhã: 89 de 90 testes válidos"
    assert len(subject) < 100 and "\n" not in subject
    assert "Piloto de memória, janela manhã de 16/11/2026" in message
    assert "1 de 90 testes não ficaram válidos" in message
    assert "Horário (Recife): das 05:00 às 10:52 (5 h 52 min)" in message
    assert "Repetidos no fim da janela: 2 (1 ficaram válidos)" in message
    assert "teste 7: Lambda 256 MB, CPU pesada a 200 req/s" in message
    assert "taxa obtida de 197,50 req/s" in message
    assert "ping" not in message.split("Testes que ficaram")[1].split("O que fazer")[0], "so os que ficaram invalidos"
    assert "logs da execução piloto-memoria/2026-11-16-manha" in message
    assert "A próxima janela começa às 12:00" in message
    assert "s3://bucket/results/piloto-memoria/2026-11-16-manha/" in message


def test_janela_completa_diz_que_nao_ha_nada_a_fazer():
    s = {**SUMMARY, "valid": 90, "retried": 0, "valid_after_retry": 0, "invalid": [], "invalid_final": []}
    subject, message = notify.summary_message(s, windows=WINDOWS)
    assert subject == "[OK] Piloto de memória, janela manhã: 90 de 90 testes válidos"
    assert "Tudo certo: os 90 testes terminaram válidos." in message
    assert "Nada. A próxima janela começa às 12:00." in message
    assert "Testes que ficaram" not in message


def test_ultima_janela_e_execucao_manual_nao_citam_proxima_janela():
    late = {**SUMMARY, "window": "noite", "valid": 90, "valid_after_retry": 0, "invalid_final": [],
            "started": {"iso": "2026-11-16T22:00:00+00:00"}, "finished": {"iso": "2026-11-17T03:50:00+00:00"}}
    assert "próxima janela" not in notify.summary_message(late, windows=WINDOWS)[1]
    manual = {**late, "window": "manual", "profile": "ensaio-conteineres"}
    subject, message = notify.summary_message(manual, windows=WINDOWS)
    assert subject.startswith("[OK] Ensaio dos contêineres, janela manual")
    assert "próxima janela" not in message


def test_alvo_que_nao_comecou_entra_no_aviso():
    s = {**SUMMARY, "valid": 90, "valid_after_retry": 0, "invalid_final": [], "failed_blocks": {"lambda-256": "KeyError"}}
    subject, message = notify.summary_message(s)
    assert subject.startswith("[ATENÇÃO]")
    assert "- Lambda 256 MB: KeyError" in message


def test_nomes_dos_testes():
    assert notify.test_name("012-lambda-pc-1024-ping-5rps") == "teste 12: Lambda com PC 1024 MB, ping (/noop) a 5 req/s"
    assert notify.test_name("003-fargate-cpu-media-50rps") == "teste 3: Fargate, CPU média a 50 req/s"
    assert notify.test_name("estranho") == "estranho"


def test_erro_que_derruba_a_janela():
    subject, message = notify.error_message("bateria", "tarde", "Traceback ...\nKeyError: 'Url'")
    assert subject == "[ERRO] Bateria, janela tarde: a execução parou"
    assert "KeyError: 'Url'" in message and "O que fazer:" in message


def test_publica_no_topico_da_loadgen():
    cloud = FakeCloud()
    assert notify.notify_summary(cloud, SUMMARY, log=lambda *_: None)
    assert cloud.sent[0]["TopicArn"] == "arn:aws:sns:us-east-1:1:topic"
    assert cloud.sent[0]["Subject"].startswith("[ATENÇÃO]")


def test_erro_ao_publicar_nao_derruba_a_janela():
    logs = []
    assert notify.notify_summary(FakeCloud(fail=True), SUMMARY, log=logs.append) is False
    assert "nao enviado" in logs[0]
