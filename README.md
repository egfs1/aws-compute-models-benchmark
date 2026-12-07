# aws-compute-models-benchmark

Código do experimento que compara o desempenho e o custo de quatro modelos de execução da AWS com a mesma API e as mesmas cargas:

- AWS Lambda (1769 MB)
- AWS Lambda com Provisioned Concurrency (1769 MB)
- Amazon ECS com Fargate (tarefas de 1 vCPU e 2 GB)
- Amazon ECS com EC2 (instâncias c7a.medium)

O trabalho é um TCC do Bacharelado em Sistemas de Informação da Universidade Federal Rural de Pernambuco (UFRPE).

## O que há aqui

| Pasta | Conteúdo |
| --- | --- |
| [app/](app) | A API em Node.js. O mesmo código é executado nas funções e nos contêineres |
| [infra/](infra) | A infraestrutura, em AWS CDK (TypeScript) |
| [config/](config) | Os parâmetros do experimento, em um único arquivo |
| [bench/](bench) | O programa que executa os testes, coleta os dados e faz as análises (Python) |
| [scripts/](scripts) | Conferência de cotas da conta e construção da imagem dos contêineres |
| [pricing/](pricing) | Os preços da AWS usados no cálculo do custo |
| [resultados/](resultados) | As tabelas e as figuras finais |
| [docs/reproducao.md](docs/reproducao.md) | O passo a passo para repetir o experimento |

## Por onde começar

- **Para conferir os resultados sem usar a AWS:** as tabelas estão em [resultados/tabelas](resultados/tabelas), e as figuras podem ser geradas de novo a partir delas. Veja a [parte A](docs/reproducao.md#a-conferir-os-resultados-sem-aws) do guia.
- **Para repetir os testes:** siga a [parte B](docs/reproducao.md#b-repetir-os-testes-na-aws). Ela cria recursos que são cobrados.

## Resumo do experimento

| Item | Valor |
| --- | --- |
| Região e arquitetura | us-east-1, x86_64 |
| Cargas | ping, CPU média (cerca de 10 ms) e CPU pesada (cerca de 50 ms) |
| Taxas | 5, 10, 25, 50, 100 e 200 requisições por segundo |
| Gerador | wrk2, com duas correções aplicadas em [infra/lib/loadgen-stack.ts](infra/lib/loadgen-stack.ts) |
| Bateria | 10 janelas entre 17 e 20/11/2026, com 72 testes cada (720 testes) |
| Cold start | Baixa taxa, de 18 a 20/11/2026, e rajadas, em 23/11/2026 |
| Diagnóstico do Fargate | Pausas na virada do minuto, em 01/12/2026 |
| Preços | 15/11/2026, sob demanda, sem nível gratuito |

Uma nova execução pode apresentar números diferentes, porque a AWS pode mudar o hardware, o software e os preços.

## Dados brutos

Os dados brutos de todos os testes estão publicados no Zenodo: [10.5281/zenodo.24952096](https://doi.org/10.5281/zenodo.24952096). São as saídas do wrk2, os metadados de cada teste, as métricas do CloudWatch, os logs de acesso dos ALBs e os grupos de log das funções e dos contêineres. A cópia publicada foi gerada pelo `make export-raw`, que troca o ID da conta, o IP do gerador e os e-mails por valores de exemplo.

## Licença

Veja [LICENSE](LICENSE). O wrk2 não faz parte deste repositório: ele é baixado e compilado durante a implantação e tem licença própria.
