"""scripts/hook_aviso_pr.py — Hook de aviso previo a `gh pr create` (CI-8).

Lee el evento JSON de Claude Code desde stdin (tool_name / tool_input.command).
Si detecta un comando `gh pr create`, ejecuta las verificaciones de CI-8 sobre
el rango local y emite un aviso por stderr si alguna regla fallaría en CI.
Siempre retorna código 0 (modo aviso no bloqueante).
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

_RAIZ_REPO = str(Path(__file__).resolve().parent.parent)
if _RAIZ_REPO not in sys.path:
    sys.path.insert(0, _RAIZ_REPO)

from scripts.verificar_politica_pr import (  # noqa: E402
    evaluar_politica_pr,
    formatear_reporte,
    recolectar_cambios,
    recolectar_commits,
)

PATRON_GH_PR_CREATE = re.compile(r"\bgh\s+pr\s+create\b")


def es_comando_crear_pr(comando: str) -> bool:
    return bool(PATRON_GH_PR_CREATE.search(comando or ""))


def _con_origin(ref: str) -> str:
    return ref if ref.startswith("origin/") else f"origin/{ref}"


def extraer_opciones_pr(comando: str) -> tuple[str, str]:
    """Extrae (--base, --body) del comando `gh pr create` si están presentes."""
    base, cuerpo = "origin/develop", ""
    try:
        tokens = shlex.split(comando)
    except ValueError:
        return base, cuerpo
    for i, tok in enumerate(tokens):
        sig = tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok in ("--base", "-B") and sig:
            base = _con_origin(sig)
        elif tok.startswith("--base=") and tok.split("=", 1)[1]:
            base = _con_origin(tok.split("=", 1)[1])
        elif tok in ("--body", "-b") and sig:
            cuerpo = sig
        elif tok.startswith("--body="):
            cuerpo = tok.split("=", 1)[1]
    return base, cuerpo


def procesar_evento(payload: str, cwd: Path | None = None) -> tuple[int, str]:
    """Evalúa el payload JSON del hook. Devuelve siempre código 0 y mensaje de aviso (o vacío)."""
    if not payload.strip():
        return 0, ""
    try:
        datos = json.loads(payload)
    except json.JSONDecodeError:
        return 0, ""

    entrada = datos.get("tool_input") if isinstance(datos, dict) else None
    comando = entrada.get("command", "") if isinstance(entrada, dict) else ""
    if not isinstance(comando, str) or not es_comando_crear_pr(comando):
        return 0, ""

    base, cuerpo = extraer_opciones_pr(comando)
    try:
        commits = recolectar_commits(base, "HEAD", cwd=cwd)
        cambios = recolectar_cambios(base, "HEAD", cwd=cwd)
    except RuntimeError:
        return 0, ""

    resultado = evaluar_politica_pr(commits, cambios, cuerpo_pr=cuerpo)
    if resultado.ok:
        return 0, ""
    aviso = (
        "[AVISO CI-8] Este PR fallaría la verificación de política en CI:\n"
        f"{formatear_reporte(resultado)}\n"
    )
    return 0, aviso


def main() -> int:
    payload = sys.stdin.read()
    codigo, aviso = procesar_evento(payload)
    if aviso:
        sys.stderr.write(aviso)
    return codigo


if __name__ == "__main__":
    sys.exit(main())
