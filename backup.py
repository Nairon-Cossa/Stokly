"""Daily SQLite/PostgreSQL backup with optional S3-compatible off-site copy."""
from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DB = Path(os.environ.get("STOKLY_DB", str(ROOT / "data" / "stokly.sqlite3")))
BACKUP_DIR = Path(os.environ.get("STOKLY_BACKUP_DIR", str(DB.parent / "backups")))
LOG = logging.getLogger("stokly.backup")


def _retention_days() -> int:
    raw = os.environ.get("STOKLY_BACKUP_RETENTION_DAYS", "30").strip()
    try:
        days = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"STOKLY_BACKUP_RETENTION_DAYS inválido: {raw}") from exc
    return max(days, 1)


def _offsite(path: Path) -> str | None:
    bucket = os.environ.get("STOKLY_BACKUP_S3_BUCKET", "").strip()
    if not bucket:
        return None
    import boto3

    client = boto3.client(
        "s3",
        endpoint_url=os.environ.get("STOKLY_BACKUP_S3_ENDPOINT") or None,
        aws_access_key_id=os.environ.get("STOKLY_BACKUP_S3_ACCESS_KEY") or None,
        aws_secret_access_key=os.environ.get("STOKLY_BACKUP_S3_SECRET_KEY") or None,
        region_name=os.environ.get("STOKLY_BACKUP_S3_REGION", "us-east-1"),
    )
    prefix = os.environ.get("STOKLY_BACKUP_S3_PREFIX", "stokly/").strip("/")
    key = f"{prefix}/{path.name}" if prefix else path.name
    client.upload_file(str(path), bucket, key)
    return f"s3://{bucket}/{key}"


def _backup_sqlite(target: Path) -> None:
    if not DB.is_file():
        raise RuntimeError(f"Base de dados não encontrada: {DB}")

    with contextlib.closing(sqlite3.connect(DB, timeout=30.0)) as source:
        source.execute("PRAGMA busy_timeout = 30000")
        with contextlib.closing(sqlite3.connect(target, timeout=30.0)) as destination:
            source.backup(destination)
            result = destination.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                target.unlink(missing_ok=True)
                raise RuntimeError(f"Backup SQLite inválido: {result}")


def _backup_postgres(target: Path) -> None:
    if not shutil.which("pg_dump"):
        raise RuntimeError("pg_dump não está instalado. Instale postgresql-client no servidor.")

    cmd = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--file",
        str(target),
        DATABASE_URL,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        target.unlink(missing_ok=True)
        stderr = (exc.stderr or "").strip()
        raise RuntimeError(f"Falha no pg_dump: {stderr or exc}") from exc

    if not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        raise RuntimeError("O pg_dump não produziu um ficheiro válido.")


def create_backup() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")

    if DATABASE_URL:
        target = BACKUP_DIR / f"stokly-{stamp}.dump"
        _backup_postgres(target)
    else:
        target = BACKUP_DIR / f"stokly-{stamp}.sqlite3"
        _backup_sqlite(target)

    remote = _offsite(target)

    cutoff = datetime.now(timezone.utc) - timedelta(days=_retention_days())
    for old in BACKUP_DIR.glob("stokly-*"):
        if not old.is_file():
            continue
        try:
            if datetime.fromtimestamp(old.stat().st_mtime, timezone.utc) < cutoff:
                old.unlink()
        except OSError:
            LOG.exception("Não foi possível remover backup antigo %s", old)

    if remote:
        LOG.info("Backup externo guardado em %s", remote)
    else:
        LOG.warning(
            "Backup guardado apenas localmente. Configure STOKLY_BACKUP_S3_BUCKET para cópia externa."
        )
    return target


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    print(create_backup())