# Perfil da AWS CLI. PROFILE (mais abaixo) e o perfil do bench (ensaio, piloto, bateria).
AWS_PROFILE_NAME ?= bench
REGION  := us-east-1

export AWS_PROFILE        := $(AWS_PROFILE_NAME)
export AWS_REGION         := $(REGION)
export AWS_DEFAULT_REGION := $(REGION)

ACCOUNT = $(shell aws sts get-caller-identity --query Account --output text)

CDK = cd infra && npx cdk
# STACK vazio = todas as stacks; make deploy STACK=fargate implanta so uma.
STACK ?=

.PHONY: export-raw cost cur figures latency decompose whoami bootstrap setup setup-apply infra-install test-infra synth diff deploy loadgen-start loadgen-stop loadgen-status \
	bench-install test-bench plan run runs collect collect-all archive report image image-local pricing lowrate burst-ensaio burst burst-analyze capacity memory fargate-diag-ensaio fargate-diag fargate-diag-analyze

# Confere com que identidade a AWS CLI esta rodando.
whoami:
	aws sts get-caller-identity

infra-install:
	cd infra && npm ci

test-infra:
	cd infra && npm run typecheck && npm test

# Uma vez por conta: cria o bucket e o repositorio de imagens do CDK.
bootstrap:
	$(CDK) bootstrap aws://$(ACCOUNT)/$(REGION)

synth:
	$(CDK) synth --strict --quiet $(STACK)

diff:
	$(CDK) diff $(STACK)

deploy:
	$(CDK) deploy $(if $(STACK),$(STACK),--all) --require-approval broadening

# Confere cotas e ativa as tags de custo. Nao altera nada sem --apply.
setup:
	python scripts/setup.py

setup-apply:
	python scripts/setup.py --apply

# Gerador de carga: cobra por hora ligado. Os agendamentos ligam e desligam nas baterias;
# fora delas, use estes alvos (piloto, conferencias) e desligue ao terminar.
LOADGEN_ID = $(shell aws cloudformation describe-stacks --stack-name loadgen --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)

loadgen-start:
	aws ec2 start-instances --instance-ids $(LOADGEN_ID)

loadgen-stop:
	aws ec2 stop-instances --instance-ids $(LOADGEN_ID)

loadgen-status:
	aws ec2 describe-instances --instance-ids $(LOADGEN_ID) --query "Reservations[0].Instances[0].[InstanceId,State.Name,PublicIpAddress,InstanceType]" --output text

# Imagem dos conteineres (precisa do Docker rodando). image-local so constroi e testa, sem AWS.
image:
	python scripts/image.py

image-local:
	python scripts/image.py --local

# Ferramenta bench (Python). O venv fica em .venv, na raiz; o bench roda de dentro de bench/,
# para o pacote bench/bench nao ser confundido com a pasta bench/ da raiz.
VENV_PY = $(abspath .venv)/bin/python
BENCH   = cd bench && $(VENV_PY) -m bench
PROFILE ?= ensaio-lambda
WINDOW  ?= manual
DATE    ?= 2026-11-16

bench-install:
	python -m venv .venv
	$(VENV_PY) -m pip install -r bench/requirements-dev.txt
	$(VENV_PY) -m pip install --no-deps -e bench

test-bench:
	cd bench && $(VENV_PY) -m pytest -q

# Ordem sorteada de uma janela, sem tocar na AWS: make plan PROFILE=piloto-memoria WINDOW=manha DATE=2026-11-19
plan:
	$(BENCH) plan --profile $(PROFILE) --window $(WINDOW) --date $(DATE)

# Roda no gerador pelo SSM e acompanha ate o fim: make run PROFILE=ensaio-lambda
run:
	$(BENCH) remote --profile $(PROFILE) --window $(WINDOW) --wait

runs:
	$(BENCH) runs

# make collect RUN=ensaio-lambda/2026-11-16-manual-101500 (depois de alguns minutos do fim): logs da Lambda e do
# API Gateway e metricas do CloudWatch. As metricas de 1 minuto somem em 15 dias.
collect:
	$(BENCH) collect --run $(RUN)

# make collect-all PROFILE=bateria: todas as execucoes terminadas do perfil (o que ja foi coletado e pulado)
collect-all:
	$(BENCH) collect --profile $(PROFILE)

# Exporta os grupos de log inteiros para logs-archive/ no bucket de resultados (antes de remover funcoes ou
# de qualquer destroy, e horas depois do ultimo teste). make archive LABEL=fim-piloto-memoria
LABEL ?=
STACKS ?=
archive:
	$(BENCH) archive $(if $(LABEL),--label $(LABEL)) $(if $(STACKS),--stacks $(STACKS))

report:
	$(BENCH) report --run $(RUN)

# Precos congelados em pricing/snapshot-<data>.json. PRICING_FLAGS=--with-ec2 inclui EC2 e EBS (pede login).
PRICING_FLAGS ?=
pricing:
	$(BENCH) pricing $(PRICING_FLAGS)

# Cenario de baixa taxa: liga as requisicoes da sonda aos reports e calcula a chance de cold start por intervalo
# Com a stack ja apagada: make lowrate SAVED=2026-11-18-0900 (refaz a analise a partir do bucket).
SAVED ?=
lowrate:
	$(BENCH) lowrate $(if $(SAVED),--saved $(SAVED))

# Rajadas de cold start pelo gerador, fora das janelas da bateria: make burst-ensaio, depois make burst, e
# alguns minutos depois make burst-analyze RUN=<id em results/rajadas/>
burst-ensaio:
	$(BENCH) burst-remote --ensaio --wait

burst:
	$(BENCH) burst-remote --wait

burst-analyze:
	$(BENCH) burst-analyze --run $(RUN)

# Diagnostico das pausas do Fargate (stack fargate-diag e gerador ligados): make fargate-diag-ensaio,
# make fargate-diag e, uns 10 min depois, make fargate-diag-analyze RUN=<id em results/fargate-diag/>
fargate-diag-ensaio:
	$(BENCH) fargate-diag run --ensaio

fargate-diag:
	$(BENCH) fargate-diag run

fargate-diag-analyze:
	$(BENCH) fargate-diag analyze --run $(RUN)

# make capacity RUNS="piloto-capacidade/2026-11-17-manual-150000": CPU por requisicao e o bloco capacity
capacity:
	$(BENCH) capacity --runs $(RUNS)

# make memory RUNS="piloto-memoria/2026-11-19-manha-060000 piloto-memoria/2026-11-19-tarde-120000 ..."
memory:
	$(BENCH) memory --runs $(RUNS)

# Modelo de custo com todas as janelas da bateria: custo por milhao, custo mensal e ponto de equilibrio.
# Sem AWS, a partir das tabelas: make cost FROM=../results/analysis/custo/tests.csv
FROM ?=
# Copia limpa dos dados brutos para publicar (conta, IP do gerador e e-mails trocados). Baixe antes o bucket:
# aws s3 sync s3://<bucket>/results SRC/results (e alb-logs, logs-archive). Nao grava na AWS.
export-raw:
	$(BENCH) export-raw --src $(SRC) --out $(OUT)

cost:
	$(BENCH) cost $(if $(FROM),--from-tests $(FROM))

# Latencia da bateria: percentis por cenario, Mann-Whitney entre modelos, Kruskal-Wallis por horario e picos.
latency:
	$(BENCH) latency

# Decomposicao da latencia da bateria: rede, entrada gerenciada, plataforma e codigo (API Gateway, platform.report e ALB).
decompose:
	$(BENCH) decompose

# Conferencia do custo com a CUR 2.0 (bucket de custos). O Parquet pede pyarrow, que o Python do MSYS2 nao instala:
# roda num Python do uv, com as mesmas dependencias fixadas do bench.
UV ?= uv
cur:
	cd bench && $(UV) run --no-project --python 3.12 --with-requirements requirements.txt --with pyarrow==21.0.0 \
		python -m bench cur

# Figuras da monografia (PDF para o LaTeX), a partir de results/analysis; rode antes memory, latency, decompose,
# cost, cur, lowrate e burst-analyze. Tambem pelo uv, por causa do matplotlib.
figures:
	cd bench && $(UV) run --no-project --python 3.12 --with-requirements requirements.txt --with matplotlib==3.10.3 --with numpy==2.3.1 python -m bench figures
