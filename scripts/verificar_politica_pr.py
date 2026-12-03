"""scripts/verificar_politica_pr.py — Verificador de política de PR (CI-8 / D78).

Valida en un rango git (base..head):
1. Formato Conventional Commits en cada commit del PR.
2. Separación de capas: ningún commit mezcla `src/` con tooling (`scripts/`, `.github/`, `.githooks/`).
3. Tamaño acotado: adiciones + borrados <= 500 líneas (excluyendo locks, migraciones, fixtures,
   snapshots y docs/*.md), con excepción explícita vía `Tamaño justificado: <motivo>` en el cuerpo del PR.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

LIMITE_LINEAS_POR_DEFECTO = 500
PREFIJOS_TOOLING = ("scripts/", ".github/", ".githooks/")
PATRON_CONVENTIONAL = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(\([a-z0-9][a-z0-9._/-]*\))?!?: .+$"
)
PATRON_JUSTIFICACION = re.compile(
    r"^\s*Tama[nñ]o\s+justificado:\s*(.+?)\s*$", re.MULTILINE | re.IGNORECASE
)


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    mensaje: str
    archivos: tuple[str, ...] = ()


@dataclass(frozen=True)
class CambioArchivo:
    ruta: str
    lineas: int


@dataclass(frozen=True)
class ResultadoPoliticaPR:
    ok: bool
    commits_invalidos: list[dict[str, str]] = field(default_factory=list)
    commits_mezclados: list[dict[str, object]] = field(default_factory=list)
    lineas_contadas: int = 0
    lineas_excluidas: int = 0
    limite_lineas: int = LIMITE_LINEAS_POR_DEFECTO
    tamano_excedido: bool = False
    justificacion_tamano: str | None = None


def es_formato_valido(mensaje: str) -> bool:
    primera_linea = mensaje.splitlines()[0].strip() if mensaje else ""
    return bool(PATRON_CONVENTIONAL.match(primera_linea))


def es_archivo_producto(ruta: str) -> bool:
    return ruta.startswith("src/")


def es_archivo_tooling(ruta: str) -> bool:
    return ruta.startswith(PREFIJOS_TOOLING)


def es_archivo_excluido(ruta: str) -> bool:
    norm = ruta.replace("\\", "/").lstrip("./")
    nombre = Path(norm).name
    if any(
        fnmatch.fnmatch(nombre, p)
        for p in ("requirements*.lock", "openapi*.json", "*baseline*.json", "*linea_base*.json")
    ):
        return True
    if any(seg in f"/{norm}" for seg in ("/alembic/versions/", "/tests/fixtures/", "/snapshots/")):
        return True
    return norm.endswith(".snap") or (norm.startswith("docs/") and norm.endswith(".md"))


def extraer_justificacion_tamano(cuerpo_pr: str) -> str | None:
    coincidencia = PATRON_JUSTIFICACION.search(cuerpo_pr or "")
    motivo = coincidencia.group(1).strip() if coincidencia else ""
    return motivo or None


def evaluar_politica_pr(
    commits: list[CommitInfo],
    cambios: list[CambioArchivo],
    cuerpo_pr: str = "",
    limite_lineas: int = LIMITE_LINEAS_POR_DEFECTO,
) -> ResultadoPoliticaPR:
    invalidos: list[dict[str, str]] = []
    mezclados: list[dict[str, object]] = []

    for commit in commits:
        sha_corto = commit.sha[:8]
        if not es_formato_valido(commit.mensaje):
            invalidos.append({"sha": sha_corto, "mensaje": commit.mensaje})
        producto = sorted(a for a in commit.archivos if es_archivo_producto(a))
        tooling = sorted(a for a in commit.archivos if es_archivo_tooling(a))
        if producto and tooling:
            mezclados.append({"sha": sha_corto, "producto": producto, "tooling": tooling})

    contadas = sum(c.lineas for c in cambios if not es_archivo_excluido(c.ruta))
    excluidas = sum(c.lineas for c in cambios if es_archivo_excluido(c.ruta))
    justificacion = extraer_justificacion_tamano(cuerpo_pr)
    excedido = contadas > limite_lineas and justificacion is None
    ok = not invalidos and not mezclados and not excedido

    return ResultadoPoliticaPR(
        ok=ok,
        commits_invalidos=invalidos,
        commits_mezclados=mezclados,
        lineas_contadas=contadas,
        lineas_excluidas=excluidas,
        limite_lineas=limite_lineas,
        tamano_excedido=excedido,
        justificacion_tamano=justificacion if contadas > limite_lineas else None,
    )


def _ejecutar_git(args: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"Error al ejecutar git {' '.join(args)}")
    return proc.stdout


def recolectar_commits(base: str, head: str, cwd: Path | None = None) -> list[CommitInfo]:
    marcador = "---COMMIT---"
    salida = _ejecutar_git(
        ["log", "--no-merges", f"--format={marcador}%n%H%x1f%s", "--name-only", f"{base}..{head}"],
        cwd=cwd,
    )
    commits: list[CommitInfo] = []
    for bloque in (b.strip() for b in salida.split(f"{marcador}\n") if b.strip()):
        lineas = bloque.splitlines()
        sha, _, mensaje = lineas[0].partition("\x1f")
        archivos = tuple(ln.strip() for ln in lineas[1:] if ln.strip())
        commits.append(CommitInfo(sha=sha, mensaje=mensaje, archivos=archivos))
    return commits


def recolectar_cambios(base: str, head: str, cwd: Path | None = None) -> list[CambioArchivo]:
    try:
        salida = _ejecutar_git(["diff", "--numstat", f"{base}...{head}"], cwd=cwd)
    except RuntimeError:
        salida = _ejecutar_git(["diff", "--numstat", f"{base}..{head}"], cwd=cwd)
    cambios: list[CambioArchivo] = []
    for linea in salida.splitlines():
        partes = linea.split("\t", 2)
        if len(partes) == 3:
            altas, bajas, ruta = partes
            total = 0 if (altas == "-" or bajas == "-") else int(altas) + int(bajas)
            cambios.append(CambioArchivo(ruta=ruta, lineas=total))
    return cambios


def formatear_reporte(resultado: ResultadoPoliticaPR) -> str:
    lineas: list[str] = ["=== Política de PR (CI-8) ==="]
    if resultado.commits_invalidos:
        lineas.append("FALLA [formato]: commits fuera de Conventional Commits:")
        for item in resultado.commits_invalidos:
            lineas.append(f"  - {item['sha']}: {item['mensaje']}")
    else:
        lineas.append("OK [formato]: todos los commits cumplen Conventional Commits.")

    if resultado.commits_mezclados:
        lineas.append("FALLA [capas]: commits que mezclan src/ con tooling:")
        for item in resultado.commits_mezclados:
            lineas.append(f"  - {item['sha']}: src={item['producto']} | tooling={item['tooling']}")
    else:
        lineas.append("OK [capas]: ningún commit mezcla src/ con tooling.")

    resumen_tamano = (
        f"{resultado.lineas_contadas} líneas contadas "
        f"(límite {resultado.limite_lineas}, excluidas {resultado.lineas_excluidas})"
    )
    if resultado.tamano_excedido:
        lineas.append(
            f"FALLA [tamaño]: {resumen_tamano}. "
            "Agregá 'Tamaño justificado: <motivo>' en el cuerpo del PR o dividilo."
        )
    elif resultado.justificacion_tamano:
        lineas.append(
            f"OK [tamaño]: {resumen_tamano} — Tamaño justificado: {resultado.justificacion_tamano}"
        )
    else:
        lineas.append(f"OK [tamaño]: {resumen_tamano}.")

    return "\n".join(lineas)


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verifica la política de PR (CI-8).")
    parser.add_argument("--base", default="origin/develop")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--pr-body", default=None)
    parser.add_argument("--pr-body-file", type=Path, default=None)
    parser.add_argument("--limite", type=int, default=LIMITE_LINEAS_POR_DEFECTO)
    parser.add_argument("--json", action="store_true", dest="como_json")
    return parser


def main(args: list[str] | None = None) -> int:
    parsed = _construir_parser().parse_args(args)
    cuerpo = parsed.pr_body
    if cuerpo is None and parsed.pr_body_file and parsed.pr_body_file.exists():
        cuerpo = parsed.pr_body_file.read_text(encoding="utf-8")
    cuerpo = os.environ.get("PR_BODY", "") if cuerpo is None else cuerpo
    res = evaluar_politica_pr(
        recolectar_commits(parsed.base, parsed.head),
        recolectar_cambios(parsed.base, parsed.head),
        cuerpo_pr=cuerpo,
        limite_lineas=parsed.limite,
    )
    salida = (
        json.dumps(asdict(res), ensure_ascii=False, indent=2)
        if parsed.como_json
        else formatear_reporte(res)
    )
    sys.stdout.write(salida + "\n")
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
