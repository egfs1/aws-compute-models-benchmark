# Como reproduzir o experimento

O guia tem duas partes. A [parte A](#a-conferir-os-resultados-sem-aws) usa as tabelas já prontas e não precisa de uma conta na AWS. A [parte B](#b-repetir-os-testes-na-aws) repete os testes.

## O que instalar

| Ferramenta | Versão usada | Para quê |
| --- | --- | --- |
| Node.js | 24 | Aplicação e CDK |
| Python | 3.12 (mínimo 3.11) | Executor dos testes e análises |
| uv | atual | Figuras e conferência com a cobrança |
| make | GNU Make | Atalhos do `Makefile` |
| Git | qualquer | A versão do código é gravada em cada teste |
| Docker | qualquer | Imagem dos contêineres (só na parte B) |
| AWS CLI | v2 | Só na parte B |

O `Makefile` usa `.venv/bin/python`, que é o caminho no Linux, no macOS, no WSL e no Python do MSYS2.

Os testes automatizados não usam a AWS:

```sh
make infra-install
make bench-install
make test-infra
make test-bench
cd app && npm test
```

## A. Conferir os resultados sem AWS

| Pasta | O que traz |
| --- | --- |
| `resultados/tabelas/latencia` | Percentis de cada teste e de cada cenário, comparações entre modelos e horários |
| `resultados/tabelas/decomposicao` | Divisão da latência em rede, entrada, plataforma e código |
| `resultados/tabelas/custo` | Custo por milhão, custo mensal, ponto de equilíbrio e sensibilidades |
| `resultados/tabelas/cur` | Comparação do custo calculado com a cobrança da AWS |
| `resultados/tabelas/piloto-memoria` | Escolha da memória do Lambda |
| `resultados/tabelas/piloto-capacidade` | CPU por requisição e número de tarefas |
| `resultados/tabelas/lowrate` | Cold start na baixa taxa |
| `resultados/tabelas/rajadas` | Cold start nas rajadas |
| `resultados/tabelas/fargate-diag` | Diagnóstico das pausas do Fargate na virada do minuto |

Para gerar as figuras de novo:

```sh
mkdir -p results
cp -r resultados/tabelas results/analysis
make figures
```

As figuras saem em `results/figuras/`. O custo também pode ser recalculado sem a AWS, a partir do uso medido em cada teste:

```sh
make cost FROM=../resultados/tabelas/custo/tests.csv
```

As outras análises (`make latency` e `make decompose`) leem os dados brutos de um bucket do S3 e só funcionam depois da parte B. Os dados brutos da execução original estão no [Zenodo](https://doi.org/10.5281/zenodo.24952096).

## B. Repetir os testes na AWS

### Antes de começar

- **Custo.** Na execução original, os quatro modelos custaram cerca de US$ 30 nas horas das dez janelas da bateria, sem contar o gerador, os pilotos, o cold start e o armazenamento. O arquivo de configuração cria um orçamento de US$ 100 com alertas por e-mail. O orçamento avisa, mas não interrompe os gastos.
- **Tempo.** Uma janela dura cerca de cinco horas. A bateria original levou quatro dias, com janelas às 5h, às 12h e às 19h no horário de Recife.
- **Conta.** Use um perfil da AWS CLI com permissão para criar os recursos. O `Makefile` espera o nome `bench`; para usar outro, acrescente `AWS_PROFILE_NAME=nome` aos comandos.
- **Acesso de rede.** Os ALBs só aceitam o endereço IP do gerador. Um teste feito do seu computador para o ALB não recebe resposta.
- **Dados pessoais.** O e-mail dos alertas fica em `config/local.yaml`, que não é versionado.

### 1. Preparar a conta

```sh
cp config/local.example.yaml config/local.yaml   # troque o e-mail
make whoami
make bootstrap
make setup
```

O `make setup` mostra as cotas da conta. Se alguma for insuficiente, `make setup-apply` pede o aumento. O mesmo comando ativa as tags de custo, mas isso só funciona depois que um recurso com as tags gera cobrança.

### 2. Criar os recursos

O repositório precisa ter pelo menos um commit, porque a imagem dos contêineres é identificada por ele.

```sh
make deploy STACK=base
make deploy STACK=loadgen
make deploy STACK=lambda
make deploy STACK=lambda-pc
make image
make deploy STACK=fargate
make deploy STACK=ec2
```

Confirme a inscrição que chega por e-mail para receber os avisos. Para o custo cobrado aparecer separado por modelo, implante pelo menos dois dias antes dos testes e execute `make setup-apply`.

A instância do gerador é cobrada enquanto está ligada, e o endereço IP dela, sempre:

```sh
make loadgen-start
make loadgen-stop
```

### 3. Ensaiar

Os ensaios usam o mesmo código com parâmetros menores e não entram na análise:

```sh
make run PROFILE=ensaio-lambda
make run PROFILE=ensaio-conteineres
make run PROFILE=ensaio-bateria
make runs
```

### 4. Pilotos (opcional)

Os valores escolhidos já estão em `config/experiment.yaml`. Para refazer a escolha:

```sh
make run PROFILE=piloto-memoria WINDOW=manha
make run PROFILE=piloto-memoria WINDOW=tarde
make run PROFILE=piloto-memoria WINDOW=noite
make collect-all PROFILE=piloto-memoria
make memory RUNS="<as três execuções>"

make run PROFILE=piloto-capacidade
make collect-all PROFILE=piloto-capacidade
make capacity RUNS="<execução>"
```

Se os valores mudarem, atualize:

- a memória, em `lambda_pc.memories_mb`, no perfil `bateria`, no perfil `ensaio-bateria`, em `lowrate.memory_mb` e em `burst.pc_memory_mb`;
- o número de tarefas, no bloco `capacity`;
- a CPU por requisição, na constante `CPU_MS` de `bench/bench/cost_model.py`.

### 5. Bateria

Há duas formas de executar:

- **Manual:** uma janela por vez, com o gerador ligado.

  ```sh
  make plan PROFILE=bateria WINDOW=manha DATE=2026-11-18   # só mostra a ordem sorteada
  make run PROFILE=bateria WINDOW=manha
  ```

- **Agendada:** em `config/experiment.yaml`, ponha `loadgen.schedules_enabled: true` e `loadgen.schedule_until` com a data do último dia. Faça commit e execute `make deploy STACK=loadgen`. As janelas começam no próprio dia da implantação, sem data de início. Ao terminar, volte para `false` e implante de novo.

A ordem dos testes é sorteada com a semente de `bench.seed`, a data e o nome da janela. Não faça nenhum `deploy` durante a bateria.

Depois de cada janela, colete os dados:

```sh
make collect-all PROFILE=bateria
make report RUN=<execução>
```

As métricas de um minuto do CloudWatch são apagadas depois de 15 dias.

### 6. Cold start

**Baixa taxa.** Em `config/experiment.yaml`, ponha `lowrate.enabled: true` e a data em `lowrate.start`. Depois:

```sh
make deploy STACK=lowrate
make lowrate                                  # ao fim das 48 horas
make archive LABEL=fim-lowrate STACKS=lowrate # algumas horas depois
cd infra && npx cdk destroy lowrate
```

O ambiente de Provisioned Concurrency desse cenário é cobrado enquanto a stack existir.

**Rajadas.** Fora das janelas da bateria, com o gerador ligado:

```sh
make burst-ensaio
make burst
make burst-analyze RUN=<execução>             # alguns minutos depois
```

### 7. Diagnóstico do Fargate (opcional)

Mede as pausas do Fargate na virada do minuto, com quatro tarefas por variante e um monitor que registra os contadores do kernel. Em `config/experiment.yaml`, ponha `fargate_diag.enabled: true`. Com o gerador ligado:

```sh
cd infra && npx cdk deploy fargate-diag --exclusively && cd ..
make fargate-diag-ensaio
make fargate-diag
make fargate-diag-analyze RUN=<execução>      # uns 10 minutos depois
make archive LABEL=fim-fargate-diag STACKS=fargate-diag
cd infra && npx cdk destroy fargate-diag
```

O `--exclusively` evita implantar de novo o gerador, que trocaria a instância.

### 8. Análises

```sh
make pricing PRICING_FLAGS=--with-ec2   # opcional: preços do dia; sem isso, valem os de 15/11/2026
make latency
make decompose
make cost
make cur                                # pelo menos dois dias depois do último teste
make figures
```

As tabelas saem em `results/analysis/`, e as figuras, em `results/figuras/`. O `make figures` precisa das tabelas de todas as análises, incluindo os pilotos e o cold start. Para gerar somente as figuras originais, use a parte A.

### 9. Apagar tudo

Os grupos de log são apagados junto com as stacks. Colete os dados e faça o arquivamento antes:

```sh
make archive LABEL=fim
cd infra
npx cdk destroy fargate ec2 lambda-pc lambda loadgen
npx cdk destroy base
```

Os buckets de resultados e de custos são mantidos de propósito. Apague-os manualmente quando não precisar mais dos dados.

## Cuidados

- O wrk2 recebe duas correções e é executado com uma única thread. Sem isso, as conexões enviam as requisições quase juntas e formam filas nos contêineres.
- A rota da carga de ping é `/noop`, porque a HTTP API do API Gateway reserva `/ping`.
- Faça commit antes de implantar o gerador. A versão gravada em cada teste vem do Git.
- Depois de mudar `app/`, faça commit e execute `make image` antes de implantar `fargate` e `ec2`.
