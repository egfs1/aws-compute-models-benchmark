# Latencia da bateria

10 janelas, 720 testes usados (ultima tentativa valida de cada cenario em cada janela), 0 tentativas fora. Latencia do cliente (wrk2), em ms.

## ping: mediana entre janelas, p50 / p99 [intervalo exato do p99]

| Taxa | lambda | lambda-pc | fargate | ec2 |
|---|---|---|---|---|
| 5 | 18,7 / 32,5 [28,9-38,4] | 19,1 / 34,8 [29,6-40,1] | 2,00 / 8,61 [4,79-14,0] | 1,88 / 4,03 [2,90-4,87] |
| 10 | 18,0 / 30,3 [27,8-33,6] | 18,8 / 31,4 [29,6-34,9] | 2,03 / 5,99 [4,29-10,2] | 2,00 / 5,96 [4,22-7,88] |
| 25 | 17,4 / 29,8 [28,4-32,7] | 18,2 / 31,7 [27,8-36,3] | 1,97 / 6,62 [4,79-10,8] | 1,87 / 4,13 [2,85-5,88] |
| 50 | 17,1 / 29,2 [28,0-32,3] | 17,2 / 29,4 [28,0-34,9] | 1,95 / 8,17 [5,71-12,8] | 1,73 / 4,47 [3,07-5,64] |
| 100 | 16,5 / 29,2 [26,9-31,0] | 16,7 / 28,9 [27,4-34,6] | 1,97 / 6,73 [4,42-12,1] | 1,72 / 4,31 [3,05-6,43] |
| 200 | 16,1 / 28,2 [26,0-35,0] | 15,9 / 27,7 [26,9-30,0] | 1,78 / 9,10 [4,48-12,0] | 1,69 / 5,08 [3,78-5,71] |

## cpu-media: mediana entre janelas, p50 / p99 [intervalo exato do p99]

| Taxa | lambda | lambda-pc | fargate | ec2 |
|---|---|---|---|---|
| 5 | 28,9 / 48,0 [39,4-52,6] | 29,4 / 44,4 [39,7-47,0] | 12,3 / 40,0 [28,7-53,7] | 7,57 / 12,1 [8,95-14,1] |
| 10 | 28,0 / 41,6 [39,9-43,9] | 29,2 / 43,6 [40,4-50,0] | 12,4 / 42,0 [21,0-52,1] | 7,75 / 11,8 [9,57-12,9] |
| 25 | 27,7 / 40,4 [39,6-44,9] | 28,0 / 40,1 [38,4-44,9] | 12,3 / 62,4 [19,8-117,7] | 7,44 / 10,7 [9,86-13,0] |
| 50 | 26,2 / 39,9 [36,5-49,5] | 27,5 / 41,1 [38,2-48,0] | 12,3 / 430,2 [27,3-955,4] | 7,55 / 11,8 [9,86-16,8] |
| 100 | 26,4 / 38,5 [37,3-44,1] | 26,2 / 38,7 [36,4-41,4] | 12,3 / 675,1 [184,7-1041,4] | 7,41 / 16,3 [15,0-18,7] |
| 200 | 26,0 / 38,4 [36,1-46,3] | 25,6 / 37,7 [35,9-42,8] | 12,2 / 561,4 [371,2-831,0] | 7,55 / 15,4 [12,8-19,0] |

## cpu-pesada: mediana entre janelas, p50 / p99 [intervalo exato do p99]

| Taxa | lambda | lambda-pc | fargate | ec2 |
|---|---|---|---|---|
| 5 | 68,5 / 87,1 [81,3-94,5] | 69,7 / 84,4 [83,1-92,4] | 52,5 / 181,2 [80,8-240,0] | 30,4 / 39,9 [37,3-43,5] |
| 10 | 68,3 / 82,9 [80,1-96,3] | 68,7 / 84,3 [80,6-87,4] | 52,4 / 392,2 [87,7-1061,9] | 30,5 / 40,3 [34,7-42,8] |
| 25 | 67,4 / 81,7 [78,9-87,7] | 67,7 / 81,9 [80,1-85,7] | 52,6 / 367,5 [254,0-479,2] | 30,3 / 40,2 [38,1-43,5] |
| 50 | 66,9 / 81,9 [78,4-85,8] | 66,9 / 81,5 [77,9-83,8] | 52,7 / 492,8 [220,2-804,4] | 30,5 / 48,7 [45,4-59,8] |
| 100 | 66,4 / 80,6 [78,0-84,0] | 66,5 / 80,2 [77,4-82,9] | 52,6 / 505,1 [308,2-698,4] | 30,4 / 52,3 [51,7-58,8] |
| 200 | 66,3 / 83,8 [77,8-86,9] | 65,9 / 80,5 [77,4-84,0] | 52,7 / 504,8 [304,9-963,6] | 30,4 / 54,9 [54,6-55,9] |

## Comparacoes entre modelos (Mann-Whitney, Holm, 5%)

230 de 324 comparacoes com diferenca. Cenarios em que cada modelo do par foi mais rapido:

| Par | Percentil | Primeiro mais rapido | Segundo mais rapido | Sem diferenca | Delta de Cliff grande |
|---|---|---|---|---|---|
| lambda x lambda-pc | p50 | 0 | 0 | 18 | 3 |
| lambda x lambda-pc | p95 | 0 | 0 | 18 | 1 |
| lambda x lambda-pc | p99 | 0 | 0 | 18 | 0 |
| lambda x fargate | p50 | 0 | 18 | 0 | 18 |
| lambda x fargate | p95 | 3 | 10 | 5 | 14 |
| lambda x fargate | p99 | 6 | 6 | 6 | 16 |
| lambda x ec2 | p50 | 0 | 18 | 0 | 18 |
| lambda x ec2 | p95 | 0 | 18 | 0 | 18 |
| lambda x ec2 | p99 | 0 | 18 | 0 | 18 |
| lambda-pc x fargate | p50 | 0 | 18 | 0 | 18 |
| lambda-pc x fargate | p95 | 3 | 10 | 5 | 14 |
| lambda-pc x fargate | p99 | 6 | 6 | 6 | 16 |
| lambda-pc x ec2 | p50 | 0 | 18 | 0 | 18 |
| lambda-pc x ec2 | p95 | 0 | 18 | 0 | 18 |
| lambda-pc x ec2 | p99 | 0 | 18 | 0 | 18 |
| fargate x ec2 | p50 | 0 | 12 | 6 | 14 |
| fargate x ec2 | p95 | 0 | 12 | 6 | 17 |
| fargate x ec2 | p99 | 0 | 12 | 6 | 16 |

## Horario (Kruskal-Wallis exato entre manha, tarde e noite)

14 de 144 testes com p < 0,05 sem correcao; 0 depois de Holm. Indicacao, nao prova.

| Modelo | Carga | Taxa | Percentil | Manha | Tarde | Noite | p | p (Holm) |
|---|---|---|---|---|---|---|---|---|
| lambda | cpu-pesada | 50 | p99 | 78,4 | 85,8 | 81,9 | 0,0014 | 0,206 |
| lambda | cpu-pesada | 100 | p99 | 78,0 | 84,0 | 81,1 | 0,0100 | 1,000 |
| lambda | cpu-media | 200 | p99 | 36,1 | 46,3 | 38,8 | 0,0200 | 1,000 |
| ec2 | ping | 5 | p99 | 2,90 | 4,24 | 4,63 | 0,0229 | 1,000 |
| lambda-pc | cpu-pesada | 100 | p99 | 77,4 | 79,8 | 82,0 | 0,0267 | 1,000 |
| lambda | ping | 100 | p99 | 26,9 | 30,8 | 30,2 | 0,0343 | 1,000 |
| lambda | cpu-pesada | 200 | p99 | 77,9 | 86,9 | 81,4 | 0,0343 | 1,000 |
| lambda-pc | cpu-pesada | 200 | p99 | 77,4 | 83,8 | 81,0 | 0,0343 | 1,000 |
| ec2 | ping | 200 | p50 | 1,64 | 1,90 | 1,68 | 0,0343 | 1,000 |
| lambda | cpu-media | 25 | p99 | 39,6 | 44,9 | 40,8 | 0,0362 | 1,000 |
| lambda-pc | cpu-media | 50 | p50 | 27,3 | 28,0 | 27,5 | 0,0362 | 1,000 |
| lambda-pc | cpu-media | 200 | p99 | 35,9 | 42,8 | 39,1 | 0,0362 | 1,000 |
| lambda | ping | 200 | p99 | 26,0 | 30,0 | 29,2 | 0,0457 | 1,000 |
| lambda | cpu-media | 10 | p50 | 28,5 | 27,7 | 27,5 | 0,0457 | 1,000 |

## Picos (testes acima de 500 ms)

| Modelo | Carga | Testes | p99 acima | Maximo acima |
|---|---|---|---|---|
| lambda | ping | 60 | 0 | 1 |
| lambda | cpu-media | 60 | 0 | 1 |
| lambda | cpu-pesada | 60 | 0 | 1 |
| lambda-pc | ping | 60 | 0 | 1 |
| lambda-pc | cpu-media | 60 | 0 | 0 |
| lambda-pc | cpu-pesada | 60 | 0 | 1 |
| fargate | ping | 60 | 0 | 0 |
| fargate | cpu-media | 60 | 17 | 29 |
| fargate | cpu-pesada | 60 | 22 | 48 |
| ec2 | ping | 60 | 0 | 0 |
| ec2 | cpu-media | 60 | 0 | 0 |
| ec2 | cpu-pesada | 60 | 0 | 0 |

## Variacao entre janelas (coeficiente de variacao)

| Modelo | Percentil | Mediana | Maximo | Cenario do maximo |
|---|---|---|---|---|
| lambda | p50 | 0,030 | 0,077 | cpu-media 5 |
| lambda | p99 | 0,093 | 0,180 | cpu-pesada 5 |
| lambda-pc | p50 | 0,036 | 0,048 | ping 25 |
| lambda-pc | p99 | 0,083 | 0,121 | ping 25 |
| fargate | p50 | 0,024 | 0,135 | ping 200 |
| fargate | p99 | 0,482 | 0,811 | cpu-pesada 10 |
| ec2 | p50 | 0,023 | 0,130 | ping 100 |
| ec2 | p99 | 0,199 | 0,645 | ping 200 |
