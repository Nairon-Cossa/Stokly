"""Restore a Stokly backup. Stop the Stokly application before running this command."""
from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DB = Path(os.environ.get("STOKLY_DB", str(ROOT / "data" / "stokly.sqlite3")))


def _confirm_restore(force: bool) -> None:
    if force or os.environ.get("STOKLY_RESTORE_FORCE", "").strip() == "1":
        return
    print("ATENÇÃO: esta operação substitui os dados actuais. Faça primeiro um backup do estado actual.")
    if input("Escreva RESTAURAR para confirmar: ").strip() != "RESTAURAR":
        raise SystemExit("Operação cancelada.")


def restore(source: Path, *, force: bool = False) -> None:
    if not source.is_file():
        raise SystemExit(f"Backup não encontrado: {source}")

    _confirm_restore(force=force)

    if DATABASE_URL:
        if source.suffix.lower() == ".sqlite3":
            raise SystemExit("DATABASE_URL está activo, mas o ficheiro indicado parece ser SQLite.")
        if not shutil.which("pg_restore"):
            raise SystemExit("pg_restore não está instalado.")
        cmd = [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--dbname",
            DATABASE_URL,
            str(source),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            raise SystemExit(f"Falha no pg_restore: {stderr or exc}") from exc
    else:
        if source.suffix.lower() == ".dump":
            raise SystemExit("DATABASE_URL não está activo, mas o ficheiro indicado é um dump PostgreSQL.")

        with contextlib.closing(sqlite3.connect(source, timeout=30.0)) as check:
            result = check.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise SystemExit(f"Backup SQLite inválido: {result}")

        DB.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix="stokly-restore-",
            suffix=".sqlite3",
            dir=DB.parent,
            delete=False,
        ) as tmp:
            temp_path = Path(tmp.name)

        try:
            with contextlib.closing(sqlite3.connect(source, timeout=30.0)) as src:
                with contextlib.closing(sqlite3.connect(temp_path, timeout=30.0)) as dst:
                    src.backup(dst)
                    if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError("A cópia restaurada não passou no teste de integridade.")
            os.replace(temp_path, DB)
            Path(f"{DB}-wal").unlink(missing_ok=True)
            Path(f"{DB}-shm").unlink(missing_ok=True)
        finally:
            temp_path.unlink(missing_ok=True)

    print("Restauro concluído. Inicie novamente o Stokly.")


if __name__ == "__main__":
    args = sys.argv[1:]
    force_flag = "--yes" in args
    positional = [a for a in args if a != "--yes"]
    if len(positional) != 1:
        raise SystemExit("Uso: python restore.py [--yes] caminho/para/backup")
    restore(Path(positional[0]).expanduser().resolve(), force=force_flag)