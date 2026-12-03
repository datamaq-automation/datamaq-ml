"""tests/unit/test_politica_pr.py — Pruebas unitarias de política de PR y hook de aviso (CI-8)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from scripts.hook_aviso_pr import es_comando_crear_pr, extraer_opciones_pr, procesar_evento
from scripts.verificar_politica_pr import (
    CambioArchivo,
    CommitInfo,
    es_archivo_excluido,
    es_formato_valido,
    evaluar_politica_pr,
    formatear_reporte,
    recolectar_cambios,
    recolectar_commits,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _crear_repo_con_base(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "develop")
    _git(repo, "config", "user.email", "test@datamaq.local")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "chore(repo): commit inicial")
    _git(repo, "branch", "base-ref")
    return repo


def test_formato_y_falla_con_hash_y_mensaje() -> None:
    assert es_formato_valido("feat(cargas): agregar lectura de reactiva Q")
    assert es_formato_valido("chore(ci): verificar política de PR")
    assert es_formato_valido("fix!: corregir contrato de salida")
    assert not es_formato_valido("arreglo rapido sin formato")
    assert not es_formato_valido("Motor NILM: cambio sin prefijo válido")

    commits = [CommitInfo(sha="abcdef123456", mensaje="WIP cambios varios", archivos=("src/a.py",))]
    res = evaluar_politica_pr(commits, [CambioArchivo("src/a.py", 10)])
    assert not res.ok and res.commits_invalidos == [
        {"sha": "abcdef12", "mensaje": "WIP cambios varios"}
    ]
    reporte = formatear_reporte(res)
    assert "abcdef12" in reporte and "WIP cambios varios" in reporte


def test_falla_commit_que_mezcla_src_y_tooling() -> None:
    commits = [
        CommitInfo(
            sha="112233445566",
            mensaje="feat(ci): mezclar código y script",
            archivos=("src/app.py", "scripts/verificar_politica_pr.py", ".github/workflows/ci.yml"),
        )
    ]
    res = evaluar_politica_pr(commits, [CambioArchivo("src/app.py", 20)])
    assert not res.ok
    assert len(res.commits_mezclados) == 1
    assert res.commits_mezclados[0]["producto"] == ["src/app.py"]
    assert res.commits_mezclados[0]["tooling"] == [
        ".github/workflows/ci.yml",
        "scripts/verificar_politica_pr.py",
    ]
    reporte = formatear_reporte(res)
    assert "src/app.py" in reporte
    assert "scripts/verificar_politica_pr.py" in reporte


def test_permite_capas_separadas_con_tests() -> None:
    commits = [
        CommitInfo("aaaa1111", "feat(cargas): regla de negocio", ("src/a.py", "tests/test_a.py")),
        CommitInfo(
            "bbbb2222", "chore(ci): ajustar workflow", (".github/workflows/ci.yml", "tests/t.py")
        ),
    ]
    res = evaluar_politica_pr(commits, [CambioArchivo("src/a.py", 120)])
    assert res.ok


def test_tamano_excedido_falla_sin_justificacion_y_pasa_con_override() -> None:
    commits = [CommitInfo("cccc3333", "feat(cargas): refactor grande", ("src/a.py",))]
    cambios = [CambioArchivo("src/a.py", 550)]
    fallido = evaluar_politica_pr(commits, cambios, cuerpo_pr="Descripción normal sin override")
    assert not fallido.ok and fallido.tamano_excedido

    justificado = evaluar_politica_pr(
        commits, cambios, cuerpo_pr="Resumen\nTamaño justificado: migración atómica de contrato"
    )
    assert justificado.ok and not justificado.tamano_excedido
    assert justificado.justificacion_tamano == "migración atómica de contrato"
    assert "migración atómica de contrato" in formatear_reporte(justificado)


def test_exclusiones_de_tamano_no_cuentan_en_el_limite() -> None:
    assert es_archivo_excluido("requirements.lock")
    assert es_archivo_excluido("requirements-dev.lock")
    assert es_archivo_excluido("alembic/versions/001_init.py")
    assert es_archivo_excluido("tests/fixtures/dia_sintetico.csv")
    assert es_archivo_excluido("docs/guia.md")
    assert es_archivo_excluido("tests/snapshots/openapi.json")
    assert not es_archivo_excluido("src/domain/cargas/services.py")

    commits = [CommitInfo("dddd4444", "chore(deps): actualizar lock y código", ("src/a.py",))]
    cambios = [
        CambioArchivo("requirements.lock", 2000),
        CambioArchivo("docs/arquitectura.md", 800),
        CambioArchivo("tests/fixtures/ejemplo.json", 600),
        CambioArchivo("src/a.py", 100),
    ]
    res = evaluar_politica_pr(commits, cambios)
    assert res.ok
    assert res.lineas_contadas == 100
    assert res.lineas_excluidas == 3400


def test_recoleccion_git_y_hook_aviso_pr(tmp_path: Path) -> None:
    repo = _crear_repo_con_base(tmp_path)
    (repo / "src").mkdir()
    (repo / "scripts").mkdir()
    (repo / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "scripts" / "y.py").write_text("y = 2\n", encoding="utf-8")
    _git(repo, "add", "src/x.py", "scripts/y.py")
    _git(repo, "commit", "-m", "commit invalido mezclando capas")
    _git(repo, "update-ref", "refs/remotes/origin/develop", "base-ref")

    assert len(recolectar_commits("base-ref", "HEAD", cwd=repo)) == 1
    assert sum(c.lineas for c in recolectar_cambios("base-ref", "HEAD", cwd=repo)) == 2
    assert not es_comando_crear_pr("git status")
    assert procesar_evento(json.dumps({"tool_input": {"command": "git status"}}), cwd=repo) == (
        0,
        "",
    )

    assert es_comando_crear_pr("gh pr create --base develop --title 'test'")
    assert extraer_opciones_pr("gh pr create --base develop --body 'hola'") == (
        "origin/develop",
        "hola",
    )
    payload = json.dumps({"tool_input": {"command": "gh pr create --base develop --title 't'"}})
    codigo, aviso = procesar_evento(payload, cwd=repo)
    assert codigo == 0 and "[AVISO CI-8]" in aviso
    assert "FALLA [formato]" in aviso and "FALLA [capas]" in aviso
