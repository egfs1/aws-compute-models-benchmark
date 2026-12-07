# Modelo de custo

10 janelas, 720 testes. Precos: snapshot-2026-11-15.json. Mes de 720 horas, trafego uniforme.

## Ponto de equilibrio contra a Lambda (req/s)

| Carga | Modelo | Primeira taxa mais barata | Fica mais barato a partir de |
|---|---|---|---|
| ping | lambda-pc | nao cruza | nao cruza |
| ping | fargate | 18,13 | 18,13 |
| ping | ec2 | 19,29 | 19,29 |
| cpu-media | lambda-pc | nao cruza | nao cruza |
| cpu-media | fargate | 14,76 | 14,76 |
| cpu-media | ec2 | 15,71 | 15,71 |
| cpu-pesada | lambda-pc | nao cruza | nao cruza |
| cpu-pesada | fargate | 8,44 | 13,52 |
| cpu-pesada | ec2 | 8,98 | 8,98 |

## PC como opcao sem cold start mais barata

| Carga | Ate (req/s) |
|---|---|
| ping | 9,09 |
| cpu-media | 9,09 |
| cpu-pesada | 7,52 |

## Sensibilidade ao alvo de CPU dos conteineres (req/s a partir da qual fica mais barato que a Lambda)

| Carga | Modelo | 40% de CPU | 60% de CPU | 80% de CPU |
|---|---|---|---|---|
| ping | fargate | 18,13 | 18,13 | 18,13 |
| ping | ec2 | 19,29 | 19,29 | 19,29 |
| ping | PC mais barato sem cold start ate | 9,09 | 9,09 | 9,09 |
| cpu-media | fargate | 14,76 | 14,76 | 14,76 |
| cpu-media | ec2 | 15,71 | 15,71 | 15,71 |
| cpu-media | PC mais barato sem cold start ate | 9,09 | 9,09 | 9,09 |
| cpu-pesada | fargate | 18,61 | 13,52 | 8,44 |
| cpu-pesada | ec2 | 14,61 | 8,98 | 8,98 |
| cpu-pesada | PC mais barato sem cold start ate | 7,52 | 7,52 | 7,52 |

## Sensibilidade a picos (taxa media, em req/s, a partir da qual fica mais barato que a Lambda)

O PC e os conteineres ficam dimensionados para o pico o mes inteiro; a Lambda paga o volume.

| Carga | Modelo | uniforme | pico de 2x | pico de 5x |
|---|---|---|---|---|
| ping | fargate | 18,13 | 18,13 | 18,13 |
| ping | ec2 | 19,29 | 19,29 | 19,29 |
| ping | PC mais barato sem cold start ate | 9,09 | 6,78 | 3,63 |
| cpu-media | fargate | 14,76 | 14,76 | 59,25 |
| cpu-media | ec2 | 15,71 | 15,71 | 25,56 |
| cpu-media | PC mais barato sem cold start ate | 9,09 | 5,97 | 3,63 |
| cpu-pesada | fargate | 13,52 | 54,20 | nao cruza |
| cpu-pesada | ec2 | 8,98 | 14,61 | nao cruza |
| cpu-pesada | PC mais barato sem cold start ate | 7,52 | 4,54 | 3,63 |

## Sensibilidade ao IPv4 das tarefas (req/s a partir da qual fica mais barato que a Lambda)

| Carga | Modelo | Sem IPv4 | Com um IPv4 por tarefa |
|---|---|---|---|
| ping | fargate | 18,13 | 19,23 |
| ping | ec2 | 19,29 | 20,40 |
| cpu-media | fargate | 14,76 | 15,66 |
| cpu-media | ec2 | 15,71 | 16,61 |
| cpu-pesada | fargate | 13,52 | 14,55 |
| cpu-pesada | ec2 | 8,98 | 9,50 |
| ping | PC mais barato sem cold start ate | 9,09 | 9,09 |
| cpu-media | PC mais barato sem cold start ate | 9,09 | 9,09 |
| cpu-pesada | PC mais barato sem cold start ate | 7,52 | 8,19 |

## Sensibilidade ao API Gateway (req/s a partir da qual fica mais barato que a Lambda)

| Carga | Modelo | Com API Gateway | Sem API Gateway |
|---|---|---|---|
| ping | fargate | 18,13 | 89,19 |
| ping | ec2 | 19,29 | 94,93 |
| cpu-media | fargate | 14,76 | 67,37 |
| cpu-media | ec2 | 15,71 | 44,74 |
| cpu-pesada | fargate | 13,52 | 37,65 |
| cpu-pesada | ec2 | 8,98 | 23,21 |

## Sensibilidade a 2 tarefas ou instancias no minimo (req/s a partir da qual fica mais barato que a Lambda)

| Carga | Modelo | 1 tarefa | 2 tarefas |
|---|---|---|---|
| ping | fargate | 18,13 | 29,05 |
| ping | ec2 | 19,29 | 31,39 |
| cpu-media | fargate | 14,76 | 23,66 |
| cpu-media | ec2 | 15,71 | 25,56 |
| cpu-pesada | fargate | 13,52 | 13,52 |
| cpu-pesada | ec2 | 8,98 | 14,61 |
| ping | PC mais barato sem cold start ate | 9,09 | 17,92 |
| cpu-media | PC mais barato sem cold start ate | 9,09 | 15,80 |
| cpu-pesada | PC mais barato sem cold start ate | 7,52 | 10,68 |

## PC com o N dos testes em todas as taxas (US$ por milhao)

| Carga | Taxa | N que a taxa pede | Custo | Custo com 22 | Razao |
|---|---|---|---|---|---|
| ping | 5 | 1 | 2,67 | 32,91 | 12,31 |
| ping | 10 | 2 | 2,67 | 17,07 | 6,38 |
| ping | 25 | 3 | 2,10 | 7,57 | 3,61 |
| ping | 50 | 6 | 2,10 | 4,40 | 2,10 |
| ping | 100 | 11 | 2,03 | 2,82 | 1,39 |
| ping | 200 | 22 | 2,02 | 2,02 | 1,00 |
| cpu-media | 5 | 1 | 2,84 | 33,07 | 11,65 |
| cpu-media | 10 | 2 | 2,84 | 17,24 | 6,07 |
| cpu-media | 25 | 3 | 2,26 | 7,73 | 3,42 |
| cpu-media | 50 | 6 | 2,26 | 4,57 | 2,02 |
| cpu-media | 100 | 11 | 2,19 | 2,98 | 1,36 |
| cpu-media | 200 | 22 | 2,18 | 2,18 | 1,00 |
| cpu-pesada | 5 | 1 | 3,52 | 33,75 | 9,60 |
| cpu-pesada | 10 | 2 | 3,51 | 17,91 | 5,10 |
| cpu-pesada | 25 | 3 | 2,93 | 8,40 | 2,87 |
| cpu-pesada | 50 | 6 | 2,93 | 5,23 | 1,79 |
| cpu-pesada | 100 | 11 | 2,86 | 3,65 | 1,28 |
| cpu-pesada | 200 | 22 | 2,86 | 2,86 | 1,00 |

## Sensibilidade a memoria da Lambda, com a duracao cobrada do piloto (req/s a partir da qual fica mais barato que a Lambda)

| Carga | Modelo | 128 MB | 256 MB | 512 MB | 1024 MB | 1769 MB |
|---|---|---|---|---|---|---|
| ping | fargate | 18,92 | 18,87 | 18,74 | 18,49 | 18,13 |
| ping | ec2 | 20,14 | 20,08 | 19,95 | 19,68 | 19,30 |
| cpu-media | fargate | 15,28 | 15,68 | 16,11 | 16,28 | 14,78 |
| cpu-media | ec2 | 16,27 | 16,69 | 17,14 | 17,33 | 15,73 |
| cpu-pesada | fargate | 13,88 | 14,04 | 14,19 | 14,34 | 13,54 |
| cpu-pesada | ec2 | 9,22 | 9,33 | 9,43 | 9,53 | 8,99 |

## Custo mensal (US$)

| Carga | Taxa | Lambda | Lambda com PC | Fargate | EC2 |
|---|---|---|---|---|---|
| ping | 1 | 3,26 | 21,86 | 58,95 | 62,76 |
| ping | 5 | 16,31 | 34,65 | 58,99 | 62,79 |
| ping | 10 | 32,61 | 69,30 | 59,03 | 62,83 |
| ping | 25 | 81,54 | 135,93 | 59,16 | 62,96 |
| ping | 50 | 163,07 | 271,85 | 59,37 | 63,17 |
| ping | 100 | 326,15 | 525,05 | 59,80 | 63,59 |
| ping | 200 | 630,46 | 1028,26 | 60,65 | 64,44 |
| cpu-media | 1 | 4,00 | 22,28 | 58,96 | 62,76 |
| cpu-media | 5 | 20,02 | 36,79 | 58,99 | 62,80 |
| cpu-media | 10 | 40,04 | 73,59 | 59,04 | 62,84 |
| cpu-media | 25 | 100,10 | 146,65 | 59,18 | 62,98 |
| cpu-media | 50 | 200,20 | 293,30 | 59,41 | 63,21 |
| cpu-media | 100 | 400,40 | 567,95 | 95,43 | 63,68 |
| cpu-media | 200 | 778,96 | 1114,06 | 167,46 | 103,95 |
| cpu-pesada | 1 | 7,00 | 24,02 | 58,96 | 62,76 |
| cpu-pesada | 5 | 35,00 | 45,47 | 58,99 | 62,80 |
| cpu-pesada | 10 | 70,00 | 90,95 | 59,04 | 62,84 |
| cpu-pesada | 25 | 175,01 | 190,05 | 130,27 | 102,33 |
| cpu-pesada | 50 | 350,02 | 380,10 | 201,60 | 141,92 |
| cpu-pesada | 100 | 700,05 | 741,53 | 344,26 | 221,09 |
| cpu-pesada | 200 | 1378,26 | 1461,23 | 629,57 | 418,77 |
