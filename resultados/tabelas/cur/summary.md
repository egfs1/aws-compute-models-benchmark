# Conferencia do custo com a CUR

10 janelas da bateria, 50 horas UTC. Custo da CUR pela tarifa publica sob demanda (sem creditos), contra o uso registrado a precos do snapshot snapshot-2026-11-15.json.

## Precos

| Item | Snapshot (US$) | Tarifas na CUR | Iguais |
|---|---|---|---|
| alb.hour | 0.0225 | 0.0225 | sim |
| alb.lcu_hour | 0.008 | 0.008 | sim |
| apigw.http_request | 1e-06 | 1e-06 | sim |
| ebs.gp3_gb_month | 0.08 | 0.08 | sim |
| ec2.c7a.medium_hour | 0.05132 | 0.05132 | sim |
| fargate.gb_hour | 0.004445 | 0.004445 | sim |
| fargate.vcpu_hour | 0.04048 | 0.04048 | sim |
| lambda.gb_second | 1.66667e-05 | 1.66667e-05 | sim |
| lambda.pc_duration_gb_second | 9.7222e-06 | 9.7222e-06 | sim |
| lambda.pc_gb_second | 4.1667e-06 | 4.1667e-06 | sim |
| lambda.request | 2e-07 | 2e-07 | sim |
| vpc.public_ipv4_hour | 0.005 | 0.005 | sim |

## Por modelo (soma das janelas, US$)

| Modelo | Cobrado | Itens do modelo | Reconstruido pelo registro | Fora do modelo | Fracao fora |
|---|---|---|---|---|---|
| lambda | 5,97 | 4,79 | 4,79 | 1,19 | 19,9% |
| lambda-pc | 12,42 | 11,23 | 11,16 | 1,19 | 9,6% |
| fargate | 3,02 | 3,01 | 3,04 | 0,02 | 0,6% |
| ec2 | 8,41 | 7,90 | 7,72 | 0,51 | 6,1% |

## Uso por item (CUR / registrado)

| Modelo | Item | CUR | Registrado | Razao | Menor e maior razao por janela | Cobrado (US$) |
|---|---|---|---|---|---|---|
| lambda | apigw.http_request | 2574867,00 | 2575351,00 | 1,000 | 1,000 a 1,000 | 2,57 |
| lambda | lambda.gb_second | 101808,56 | 101824,34 | 1,000 | 1,000 a 1,000 | 1,70 |
| lambda | lambda.request | 2574849,00 | 2575351,00 | 1,000 | 1,000 a 1,000 | 0,51 |
| lambda-pc | lambda.pc_gb_second | 1723218,00 | 1710263,67 | 1,008 | 0,994 a 1,019 | 7,18 |
| lambda-pc | apigw.http_request | 2574860,00 | 2575384,00 | 1,000 | 1,000 a 1,000 | 2,57 |
| lambda-pc | lambda.pc_duration_gb_second | 95372,48 | 97484,26 | 0,978 | 0,975 a 0,982 | 0,93 |
| lambda-pc | lambda.request | 2574844,00 | 2575384,00 | 1,000 | 1,000 a 1,000 | 0,51 |
| lambda-pc | lambda.gb_second | 2173,60 | - | - | - a - | 0,04 |
| fargate | fargate.vcpu_hour | 37,90 | 38,64 | 0,981 | 0,970 a 1,000 | 1,53 |
| fargate | alb.hour | 50,00 | 50,00 | 1,000 | 1,000 a 1,000 | 1,13 |
| fargate | fargate.gb_hour | 75,80 | 77,28 | 0,981 | 0,970 a 1,000 | 0,34 |
| fargate | alb.lcu_hour | 1,45 | 0,65 | 2,226 | 1,755 a 2,400 | 0,01 |
| ec2 | ec2.c7a.medium_hour | 123,69 | 120,59 | 1,026 | 1,022 a 1,034 | 6,35 |
| ec2 | alb.hour | 50,00 | 50,00 | 1,000 | 1,000 a 1,000 | 1,13 |
| ec2 | ebs.gp3_gb_month | 5,18 | 5,02 | 1,031 | 1,026 a 1,039 | 0,41 |
| ec2 | alb.lcu_hour | 1,24 | 0,61 | 2,037 | 1,750 a 2,176 | 0,01 |
| ipv4 | vpc.public_ipv4_hour | 368,62 | 359,22 | 1,026 | 1,000 a 1,054 | 1,84 |

No PC, os platform.report nao dizem que invocacao transbordou: a duracao a preco de PC mais a sob demanda soma 97546,08 GB-s na CUR, contra 97484,26 registrados (razao 1,001).
As LCUs registradas sao so as dos trechos medidos (ConsumedLCUs do CloudWatch); a CUR cobra tambem o aquecimento e as checagens.

## Fora do modelo (US$)

| Modelo | Item | Uso | Cobrado |
|---|---|---|---|
| lambda | AmazonCloudWatch USE1-VendedLog-Bytes | 2,243 | 1,12 |
| lambda | AmazonApiGateway DataTransfer-Out-Bytes | 0,722 | 0,06 |
| lambda-pc | AmazonCloudWatch USE1-VendedLog-Bytes | 2,241 | 1,12 |
| lambda-pc | AmazonApiGateway DataTransfer-Out-Bytes | 0,762 | 0,07 |
| fargate | AWSELB DataTransfer-Regional-Bytes | 1,677 | 0,02 |
| ec2 | AmazonCloudWatch CW:MetricMonitorUsage | 1,656 | 0,50 |
| ec2 | AWSELB DataTransfer-Regional-Bytes | 1,637 | 0,02 |

## Lambda e PC hora a hora

40 horas com trafego. Diferenca de requisicoes (CUR menos registrado): de -48 a 11; a maior em lambda as 2026-11-18T08:00Z. Detalhe em hours.csv.

