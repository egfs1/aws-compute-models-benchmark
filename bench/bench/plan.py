"""Ordem dos testes de uma janela: aleatorizacao estratificada e reproduzivel.

Blocos por alvo (modelo e memoria) em ordem sorteada. Dentro de cada bloco, os cenarios sao agrupados
pela capacidade que usam; a ordem dos grupos e a ordem dentro de cada grupo sao sorteadas. A semente
de cada janela combina a semente do experimento, a data e o nome da janela, entao a mesma ordem pode
ser refeita.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass

from .config import CONTAINER_MODELS, Profile, tasks_per_instance


@dataclass(frozen=True)
class Target:
    """Uma configuracao medida: um modelo, e a memoria quando for Lambda."""

    model: str
    memory_mb: int | None = None

    @property
    def key(self) -> str:
        return f"{self.model}-{self.memory_mb}" if self.memory_mb else self.model


@dataclass(frozen=True)
class TestSpec:
    __test__ = False  # nao e um teste do pytest, apesar do nome

    position: int
    test_id: str
    target: Target
    load: str
    path: str
    rate: int
    capacity: int | None  # tarefas/instancias nos conteineres; None nas Lambdas

    def to_dict(self) -> dict:
        d = asdict(self)
        d["target"] = {"model": self.target.model, "memory_mb": self.target.memory_mb, "key": self.target.key}
        return d


def targets_of(profile: Profile) -> list[Target]:
    out: list[Target] = []
    for model in profile.models:
        if model == "lambda":
            out += [Target("lambda", m) for m in profile.memories_mb]
        elif model == "lambda-pc":
            if not profile.pc_memories_mb:
                raise ValueError("lambda_pc.memories_mb vazio: a lambda-pc so entra depois do piloto de memoria")
            out += [Target("lambda-pc", m) for m in profile.pc_memories_mb]
        else:
            out.append(Target(model))
    return out


def window_seed(seed: int, date: str, window: str) -> str:
    return f"{seed}:{date}:{window}"


def capacity_for(target: Target, load: str, rate: int, capacity: dict | None, per_instance: int = 1) -> int | None:
    """Tarefas do cenario nos conteineres, do bloco capacity do experiment.yaml (piloto de capacidade). Sem valor,
    uma instancia cheia: 1 tarefa, ou 2 no ec2-intel. O valor precisa encher as instancias (multiplo de per_instance)."""
    if target.model not in CONTAINER_MODELS:
        return None
    n = int(((capacity or {}).get(target.model) or {}).get(load, {}).get(rate, per_instance))
    if n % per_instance:
        raise ValueError(f"capacity de {target.model} {load} {rate}: {n} tarefas, nao multiplo de {per_instance}")
    return n


def build_plan(profile: Profile, date: str, window: str, capacity: dict | None = None) -> list[TestSpec]:
    rng = random.Random(window_seed(profile.seed, date, window))
    blocks = targets_of(profile)
    rng.shuffle(blocks)

    tests: list[TestSpec] = []
    for target in blocks:
        scenarios = [((load, path), rate) for load, path in profile.loads.items() for rate in profile.rates_for(load)]
        groups: dict[int | None, list] = {}
        for (load, path), rate in scenarios:
            per = tasks_per_instance(profile.raw, target.model) if profile.raw else 1
            groups.setdefault(capacity_for(target, load, rate, capacity, per), []).append((load, path, rate))
        # Ordena antes de sortear: a ordem de insercao do dicionario nao pode influenciar o resultado.
        group_keys = sorted(groups, key=lambda k: -1 if k is None else k)
        rng.shuffle(group_keys)
        for key in group_keys:
            items = sorted(groups[key])
            rng.shuffle(items)
            for load, path, rate in items:
                pos = len(tests) + 1
                test_id = f"{pos:03d}-{target.key}-{load}-{rate}rps"
                tests.append(TestSpec(pos, test_id, target, load, path, rate, key))
    return tests
