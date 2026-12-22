"""Daily SQLite/PostgreSQL backup with optional S3-compatible off-site copy."""
import os, sqlite3, subprocess, shutil, logging
from pathlib import Path
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent
DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
DB = Path(os.environ.get('STOKLY_DB', str(ROOT / 'data' / 'stokly.sqlite3')))
BACKUP_DIR = Path(os.environ.get('STOKLY_BACKUP_DIR', str(DB.parent / 'backups')))
LOG = logging.getLogger('stokly.backup')


def _offsite(path: Path):
    bucket = os.environ.get('STOKLY_BACKUP_S3_BUCKET', '').strip()
    if not bucket:
        return None
    import boto3
    client = boto3.client(
        's3',
        endpoint_url=os.environ.get('STOKLY_BACKUP_S3_ENDPOINT') or None,
        aws_access_key_id=os.environ.get('STOKLY_BACKUP_S3_ACCESS_KEY') or None,
        aws_secret_access_key=os.environ.get('STOKLY_BACKUP_S3_SECRET_KEY') or None,
        region_name=os.environ.get('STOKLY_BACKUP_S3_REGION', 'us-east-1'),
    )
    prefix = os.environ.get('STOKLY_BACKUP_S3_PREFIX', 'stokly/').strip('/')
    key = f'{prefix}/{path.name}' if prefix else path.name
    client.upload_file(str(path), bucket, key)
    return f's3://{bucket}/{key}'


def create_backup():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
    if DATABASE_URL:
        if not shutil.which('pg_dump'):
            raise RuntimeError('pg_dump não está instalado. Instale postgresql-client no servidor.')
        target = BACKUP_DIR / f'stokly-{stamp}.dump'
        subprocess.run(['pg_dump', '--format=custom', '--no-owner', '--file', str(target), DATABASE_URL], check=True, capture_output=True, text=True)
        if not target.is_file() or target.stat().st_size == 0:
            raise RuntimeError('O pg_dump não produziu um ficheiro válido.')
    else:
        if not DB.is_file():
            raise RuntimeError(f'Base de dados não encontrada: {DB}')
        target = BACKUP_DIR / f'stokly-{stamp}.sqlite3'
        with sqlite3.connect(DB) as source, sqlite3.connect(target) as destination:
            source.backup(destination)
            result = destination.execute('PRAGMA integrity_check').fetchone()[0]
            if result != 'ok':
                target.unlink(missing_ok=True)
                raise RuntimeError(f'Backup SQLite inválido: {result}')
    remote = _offsite(target)
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(os.environ.get('STOKLY_BACKUP_RETENTION_DAYS', '30')))
    for old in BACKUP_DIR.glob('stokly-*'):
        try:
            if datetime.fromtimestamp(old.stat().st_mtime, timezone.utc) < cutoff:
                old.unlink()
        except OSError:
            LOG.exception('Não foi possível remover backup antigo %s', old)
    if remote:
        LOG.info('Backup externo guardado em %s', remote)
    else:
        LOG.warning('Backup guardado apenas localmente. Configure STOKLY_BACKUP_S3_BUCKET para cópia externa.')
    return target


if __name__ == '__main__':
    print(create_backup())
