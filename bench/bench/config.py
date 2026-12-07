"""Leitura de config/experiment.yaml e resolucao de um perfil (ensaio, piloto, bateria)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# No gerador, o user data copia o experiment.yaml para ca.
INSTALLED_CONFIG = Path("/opt/bench/experiment.yaml")

MODELS = ("lambda", "lambda-pc", "fargate", "ec2", "ec2-intel")
CONTAINER_MODELS = ("fargate", "ec2", "ec2-intel")


def tasks_per_instance(raw: dict, model: str) -> int:
    """Tarefas de 1 vCPU por instancia: 2 no ec2-intel (uma por thread), 1 nos outros."""
    if model == "ec2-intel":
        return int(raw["containers"]["ec2_intel"]["tasks_per_instance"])
    return 1


def find_config(explicit: str | None = None) -> Path:
    """--config, depois BENCH_CONFIG, depois a copia do gerador, depois config/ subindo a partir daqui."""
    if explicit:
        return Path(explicit)
    if os.environ.get("BENCH_CONFIG"):
        return Path(os.environ["BENCH_CONFIG"])
    if INSTALLED_CONFIG.exists():
        return INSTALLED_CONFIG
    here = Path(__file__).resolve().parent
    for parent in [Path.cwd(), *Path.cwd().parents, here, *here.parents]:
        candidate = parent / "config" / "experiment.yaml"
        if candidate.exists():
            return candidate
    raise FileNotFoundError("config/experiment.yaml nao encontrado; use --config ou BENCH_CONFIG")


def load_raw(path: Path) -> dict:
    with open(path, encoding="utf8") as f:
        return yaml.safe_load(f)


@dataclass(frozen=True)
class Wrk2Settings:
    threads: int
    connections_factor: float
    min_connections: int
    max_connections: int
    warmup_latency_ms: float
    calibration_s: int = 10
    timeout_s: int = 30


@dataclass(frozen=True)
class Profile:
    """Parametros efetivos de uma execucao: os da bateria com o que o perfil sobrescreve."""

    name: str
    project: str
    region: str
    seed: int
    models: tuple[str, ...]
    memories_mb: tuple[int, ...]
    pc_memories_mb: tuple[int, ...]
    loads: dict[str, str]  # nome -> caminho com query
    rates: tuple[int, ...]
    warmup_s: int
    duration_s: int
    pause_s: int
    wrk2: Wrk2Settings
    min_rate_fraction: float
    max_generator_cpu: float
    provisioned_concurrency: int
    # Fracao de requisicoes com erro tolerada na medicao (arredondada para cima: sempre ao menos 1 erro).
    max_error_fraction: float = 0.0
    # Taxas por carga, quando o perfil precisa de taxas diferentes em cada uma (piloto de capacidade).
    rates_by_load: dict = field(default_factory=dict)
    raw: dict = field(repr=False, compare=False, default_factory=dict)

    def rates_for(self, load: str) -> tuple[int, ...]:
        return tuple(self.rates_by_load.get(load, self.rates))

    @property
    def is_ensaio(self) -> bool:
        return self.name.startswith("ensaio")


def resolve_profile(raw: dict, name: str) -> Profile:
    bench = raw["bench"]
    profiles = bench.get("profiles", {})
    if name not in profiles:
        raise ValueError(f"perfil '{name}' nao existe; perfis: {', '.join(sorted(profiles))}")
    over = profiles[name] or {}

    models = tuple(over.get("models", MODELS))
    unknown = [m for m in models if m not in MODELS]
    if unknown:
        raise ValueError(f"modelos desconhecidos no perfil {name}: {unknown}")

    all_loads: dict[str, str] = bench["loads"]
    load_names = over.get("loads", list(all_loads))
    missing = [l for l in load_names if l not in all_loads]
    if missing:
        raise ValueError(f"cargas desconhecidas no perfil {name}: {missing}")

    memories = tuple(over.get("memories_mb", raw["lambda"]["memories_mb"]))
    lambda_memories = set(raw["lambda"]["memories_mb"])
    if not set(memories) <= lambda_memories:
        raise ValueError(f"memorias do perfil {name} fora de lambda.memories_mb: {sorted(set(memories) - lambda_memories)}")

    rates_by_load = {l: tuple(int(r) for r in rs) for l, rs in (over.get("rates_by_load") or {}).items()}
    extra = [l for l in rates_by_load if l not in load_names]
    if extra:
        raise ValueError(f"rates_by_load do perfil {name} cita cargas fora do perfil: {extra}")

    w = bench["wrk2"]
    v = bench["validation"]
    return Profile(
        name=name,
        project=raw["project"],
        region=raw["region"],
        seed=int(over.get("seed", bench["seed"])),
        models=models,
        memories_mb=memories,
        pc_memories_mb=tuple((raw.get("lambda_pc") or {}).get("memories_mb") or []),
        loads={l: all_loads[l] for l in load_names},
        rates=tuple(over.get("rates", bench["rates"])),
        warmup_s=int(over.get("warmup_s", bench["warmup_s"])),
        duration_s=int(over.get("duration_s", bench["duration_s"])),
        pause_s=int(over.get("pause_s", bench["pause_s"])),
        wrk2=Wrk2Settings(
            threads=int(w["threads"]),
            connections_factor=float(w["connections_factor"]),
            min_connections=int(w["min_connections"]),
            max_connections=int(w["max_connections"]),
            warmup_latency_ms=float(w["warmup_latency_ms"]),
            calibration_s=int(w.get("calibration_s", 10)),
            timeout_s=int(w.get("timeout_s", 30)),
        ),
        min_rate_fraction=float(v["min_rate_fraction"]),
        max_generator_cpu=float(v["max_generator_cpu"]),
        provisioned_concurrency=int((raw.get("lambda_pc") or {}).get("provisioned_concurrency", 0)),
        max_error_fraction=float(v.get("max_error_fraction", 0.0)),
        rates_by_load=rates_by_load,
        raw=raw,
    )


def load_profile(name: str, config_path: str | None = None) -> Profile:
    return resolve_profile(load_raw(find_config(config_path)), name)
