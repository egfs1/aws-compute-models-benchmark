"""Pacote dos dados brutos para publicacao (bench export-raw).

Le uma copia local do bucket de resultados (results/, alb-logs/ e logs-archive/, baixada com `aws s3 sync`), troca
os dados que identificam a conta e o gerador e grava uma copia limpa, com um manifesto SHA-256 e um README.

Trocas (os valores reais nunca ficam no codigo nem no Git: chegam em tempo de execucao):
- ID da conta AWS (12 digitos)             -> 000000000000
- IP publico do gerador de carga (EIP)      -> 192.0.2.10 (faixa reservada para documentacao, RFC 5737)
- outros IPs de fora da AWS (--other-ip)   -> 198.51.100.1, .2, ... (outra faixa da RFC 5737, um por IP)
- textos extras (e-mail, usuario)          -> <removido>

Arquivos .gz sao descomprimidos, limpos e comprimidos de novo (gzip com mtime 0, para o pacote ser reprodutivel). Os de
texto (json, jsonl, csv, txt, md, log, yaml, out) sao limpos direto. Qualquer outro arquivo e copiado so se nao contiver
nenhum dos valores trocados; senao, a exportacao para. No fim, uma varredura procura o que sobrou: os valores trocados,
chaves de acesso da AWS e enderecos de e-mail.
"""

from __future__ import annotations

import gzip
import hashlib
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

ACCOUNT_PLACEHOLDER = "000000000000"
IP_PLACEHOLDER = "192.0.2.10"
OTHER_IP_PREFIX = "198.51.100."
TEXT_PLACEHOLDER = "<removido>"
TEXT_SUFFIXES = {".json", ".jsonl", ".csv", ".txt", ".md", ".log", ".yaml", ".yml", ".out", ".err", ".tsv"}
PREFIXES = ("results", "alb-logs", "logs-archive")
ACCESS_KEY = re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
EMAIL = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
EMAIL_OK = (b"@example.com", b"@amazon.com", b"@amazonaws.com")


@dataclass
class Report:
    files: int = 0
    bytes_in: int = 0
    replaced: dict[str, int] = field(default_factory=dict)
    leftovers: list[str] = field(default_factory=list)


def pairs_for(account_id: str, generator_ips: list[str], extras: list[str] | None = None,
              other_ips: list[str] | None = None) -> list[tuple[bytes, bytes]]:
    """Trocas em ordem: as mais longas primeiro, para um valor nao estragar outro."""
    out = [(account_id.encode(), ACCOUNT_PLACEHOLDER.encode())]
    out += [(ip.encode(), IP_PLACEHOLDER.encode()) for ip in generator_ips]
    out += [(ip.encode(), f"{OTHER_IP_PREFIX}{i}".encode()) for i, ip in enumerate(other_ips or [], start=1)]
    out += [(x.encode(), TEXT_PLACEHOLDER.encode()) for x in (extras or []) if x]
    return sorted(out, key=lambda p: -len(p[0]))


def scrub(data: bytes, pairs: list[tuple[bytes, bytes]], counts: dict[str, int] | None = None) -> bytes:
    for old, new in pairs:
        n = data.count(old)
        if n:
            data = data.replace(old, new)
            if counts is not None:
                counts[new.decode()] = counts.get(new.decode(), 0) + n
    return data


def leftovers(data: bytes, pairs: list[tuple[bytes, bytes]]) -> list[str]:
    """O que ainda parece sensivel depois da troca."""
    found = []
    if any(old in data for old, _ in pairs):
        found.append("valor trocado")
    if ACCESS_KEY.search(data):
        found.append("chave de acesso")
    emails = [m.group(0) for m in EMAIL.finditer(data) if not m.group(0).lower().endswith(EMAIL_OK)]
    if emails:
        found.append("e-mail: " + ", ".join(sorted({e.decode(errors="replace") for e in emails})[:3]))
    return found


def export_file(src: Path, dst: Path, pairs: list[tuple[bytes, bytes]], report: Report) -> None:
    raw = src.read_bytes()
    report.files += 1
    report.bytes_in += len(raw)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix == ".gz":
        try:
            data = gzip.decompress(raw)
        except OSError:
            data = None
        if data is not None:
            clean = scrub(data, pairs, report.replaced)
            for problem in leftovers(clean, pairs):
                report.leftovers.append(f"{dst}: {problem}")
            dst.write_bytes(gzip.compress(clean, mtime=0) if clean != data else raw)
            return
    if src.suffix.lower() in TEXT_SUFFIXES:
        clean = scrub(raw, pairs, report.replaced)
        for problem in leftovers(clean, pairs):
            report.leftovers.append(f"{dst}: {problem}")
        dst.write_bytes(clean)
        return
    if any(old in raw for old, _ in pairs):
        raise SystemExit(f"{src}: arquivo binario com um valor a trocar; trate-o antes de publicar")
    shutil.copyfile(src, dst)


def export_tree(src_root: Path, out_root: Path, pairs: list[tuple[bytes, bytes]],
                prefixes: tuple[str, ...] = PREFIXES, log=print) -> Report:
    report = Report()
    for prefix in prefixes:
        base = src_root / prefix
        if not base.exists():
            continue
        for src in sorted(p for p in base.rglob("*") if p.is_file()):
            # o caminho tambem leva a conta (os logs do ALB ficam em AWSLogs/<conta>/...)
            rel = scrub(src.relative_to(src_root).as_posix().encode(), pairs).decode()
            export_file(src, out_root / rel, pairs, report)
            if report.files % 5000 == 0:
                log(f"{report.files} arquivos")
    return report


def write_manifest(out_root: Path) -> Path:
    lines = []
    for p in sorted(x for x in out_root.rglob("*") if x.is_file() and x.name != "SHA256SUMS"):
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{h}  {p.relative_to(out_root).as_posix()}")
    path = out_root / "SHA256SUMS"
    path.write_text("\n".join(lines) + "\n", encoding="utf8", newline="\n")
    return path
