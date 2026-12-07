# Piloto de capacidade

Alvo de CPU por tarefa: 60%.

| Modelo | Carga | CPU por requisicao (ms) |
|---|---|---|
| fargate | ping | 0.27 |
| fargate | cpu-media | 10.47 |
| fargate | cpu-pesada | 50.61 |
| ec2 | ping | 0.07 |
| ec2 | cpu-media | 5.77 |
| ec2 | cpu-pesada | 28.69 |
| ec2-intel | ping | 0.16 |
| ec2-intel | cpu-media | 9.35 |
| ec2-intel | cpu-pesada | 45.98 |

```yaml
capacity:
  fargate:
    ping: {5: 1, 10: 1, 25: 1, 50: 1, 100: 1, 200: 1}
    cpu-media: {5: 1, 10: 1, 25: 1, 50: 1, 100: 2, 200: 4}
    cpu-pesada: {5: 1, 10: 1, 25: 3, 50: 5, 100: 9, 200: 17}
  ec2:
    ping: {5: 1, 10: 1, 25: 1, 50: 1, 100: 1, 200: 1}
    cpu-media: {5: 1, 10: 1, 25: 1, 50: 1, 100: 1, 200: 2}
    cpu-pesada: {5: 1, 10: 1, 25: 2, 50: 3, 100: 5, 200: 10}
  ec2-intel:
    ping: {5: 2, 10: 2, 25: 2, 50: 2, 100: 2, 200: 2}
    cpu-media: {5: 2, 10: 2, 25: 2, 50: 2, 100: 2, 200: 4}
    cpu-pesada: {5: 2, 10: 2, 25: 2, 50: 4, 100: 8, 200: 16}
```
