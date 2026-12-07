# Piloto de memoria

Execucoes: piloto-memoria/2026-11-16-manha-080028, piloto-memoria/2026-11-16-tarde-150001, piloto-memoria/2026-11-16-noite-220004. Precos: snapshot-2026-11-15.json.

**Memoria escolhida (p95 < 100 ms): 1769 MB** (mais barata entre as que cumprem o limite em todos os cenarios).

| Memoria (MB) | Cenarios no limite | Custo medio (US$/milhao) | Pior p95 (ms) |
|---|---|---|---|
| 128 | 6/18 | 1,7775 | 713,7 |
| 256 | 12/18 | 1,7549 | 368,4 |
| 512 | 12/18 | 1,7351 | 192,4 |
| 1024 | 12/18 | 1,7275 | 108,7 |
| 1769 | 18/18 | 1,8319 | 76,5 |

Sensibilidade: 50 ms -> 1024 MB; 100 ms -> 1769 MB; 200 ms -> 1024 MB.
