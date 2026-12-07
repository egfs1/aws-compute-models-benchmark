# Rajadas 2026-11-23-144944

Rajadas de 50 requisicoes simultaneas; dados em results/rajadas/2026-11-23-144944/.

| Configuracao | Carga | Rajada | Req. | Erros | Fria (init no caminho) | Novo sem init | Init mediana (ms) | Servidor mediana: fria / nao fria (ms) | Total mediana / p90 (ms) |
|---|---|---|---|---|---|---|---|---|---|
| lambda-1024 | cpu-media | apos-reinicio | 200 | 0 | 197 | 0 | 173 | 347 / 258 | 376 / 432 |
| lambda-1024 | cpu-media | em-seguida | 200 | 0 | 0 | 0 | - | - / 36 | 74 / 121 |
| lambda-1024 | cpu-pesada | apos-reinicio | 200 | 0 | 199 | 0 | 175 | 418 / 419 | 452 / 532 |
| lambda-1024 | cpu-pesada | em-seguida | 200 | 0 | 0 | 1 | - | - / 101 | 128 / 181 |
| lambda-1024 | ping | apos-reinicio | 200 | 0 | 188 | 0 | 173 | 318 / 221 | 345 / 403 |
| lambda-1024 | ping | em-seguida | 200 | 0 | 0 | 0 | - | - / 31 | 76 / 124 |
| lambda-128 | cpu-media | apos-reinicio | 200 | 0 | 200 | 0 | 180 | 1091 / - | 1118 / 1356 |
| lambda-128 | cpu-media | em-seguida | 200 | 0 | 0 | 0 | - | - / 135 | 159 / 204 |
| lambda-128 | cpu-pesada | apos-reinicio | 200 | 0 | 200 | 0 | 180 | 1660 / - | 1710 / 1915 |
| lambda-128 | cpu-pesada | em-seguida | 200 | 0 | 0 | 0 | - | - / 692 | 714 / 763 |
| lambda-128 | ping | apos-reinicio | 200 | 0 | 192 | 0 | 180 | 340 / 246 | 385 / 453 |
| lambda-128 | ping | em-seguida | 200 | 0 | 0 | 0 | - | - / 30 | 72 / 133 |
| lambda-1769 | cpu-media | apos-reinicio | 200 | 0 | 192 | 0 | 174 | 333 / 232 | 357 / 423 |
| lambda-1769 | cpu-media | em-seguida | 200 | 0 | 0 | 0 | - | - / 36 | 74 / 125 |
| lambda-1769 | cpu-pesada | apos-reinicio | 200 | 0 | 198 | 0 | 174 | 374 / 332 | 400 / 477 |
| lambda-1769 | cpu-pesada | em-seguida | 200 | 0 | 0 | 0 | - | - / 76 | 116 / 174 |
| lambda-1769 | ping | apos-reinicio | 200 | 0 | 188 | 0 | 175 | 319 / 207 | 348 / 415 |
| lambda-1769 | ping | em-seguida | 200 | 0 | 0 | 0 | - | - / 30 | 71 / 118 |
| lambda-256 | cpu-media | apos-reinicio | 200 | 0 | 200 | 0 | 177 | 533 / - | 590 / 676 |
| lambda-256 | cpu-media | em-seguida | 200 | 0 | 0 | 0 | - | - / 74 | 102 / 159 |
| lambda-256 | cpu-pesada | apos-reinicio | 200 | 0 | 200 | 0 | 175 | 806 / - | 837 / 900 |
| lambda-256 | cpu-pesada | em-seguida | 200 | 0 | 0 | 0 | - | - / 347 | 369 / 419 |
| lambda-256 | ping | apos-reinicio | 200 | 0 | 192 | 0 | 177 | 322 / 238 | 352 / 405 |
| lambda-256 | ping | em-seguida | 200 | 0 | 0 | 0 | - | - / 28 | 65 / 113 |
| lambda-512 | cpu-media | apos-reinicio | 200 | 0 | 197 | 0 | 174 | 398 / 352 | 435 / 520 |
| lambda-512 | cpu-media | em-seguida | 200 | 0 | 0 | 0 | - | - / 49 | 89 / 139 |
| lambda-512 | cpu-pesada | apos-reinicio | 200 | 0 | 200 | 0 | 178 | 540 / - | 567 / 632 |
| lambda-512 | cpu-pesada | em-seguida | 200 | 0 | 0 | 0 | - | - / 181 | 206 / 253 |
| lambda-512 | ping | apos-reinicio | 200 | 0 | 187 | 0 | 176 | 327 / 213 | 345 / 408 |
| lambda-512 | ping | em-seguida | 200 | 0 | 0 | 0 | - | - / 39 | 73 / 111 |
| lambda-pc-1769 | cpu-media | pc | 200 | 0 | 0 | 7 | - | - / 37 | 74 / 117 |
| lambda-pc-1769 | cpu-media | pc-em-seguida | 200 | 0 | 0 | 11 | - | - / 36 | 66 / 109 |
| lambda-pc-1769 | cpu-pesada | pc | 200 | 0 | 0 | 1 | - | - / 73 | 105 / 154 |
| lambda-pc-1769 | cpu-pesada | pc-em-seguida | 200 | 0 | 0 | 8 | - | - / 72 | 111 / 154 |
| lambda-pc-1769 | ping | pc | 200 | 0 | 0 | 0 | - | - / 31 | 72 / 116 |
| lambda-pc-1769 | ping | pc-em-seguida | 200 | 0 | 0 | 0 | - | - / 29 | 70 / 121 |
| lambda-pc-1769 | ping | transbordo | 50 | 0 | 15 | 23 | 194 | 358 / 46 | 103 / 422 |
| lambda-pc-1769 | ping | transbordo-em-seguida | 50 | 0 | 0 | 0 | - | - / 35 | 102 / 128 |
