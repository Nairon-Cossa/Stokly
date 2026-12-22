"""Restore a Stokly backup. Stop the Stokly application before running this command."""
import os, sqlite3, subprocess, shutil, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
DB = Path(os.environ.get('STOKLY_DB', str(ROOT / 'data' / 'stokly.sqlite3')))


def restore(source: Path):
    if not source.is_file():
        raise SystemExit(f'Backup não encontrado: {source}')
    print('ATENÇÃO: esta operação substitui os dados actuais. Faça primeiro um backup do estado actual.')
    if input('Escreva RESTAURAR para confirmar: ').strip() != 'RESTAURAR':
        raise SystemExit('Operação cancelada.')
    if DATABASE_URL:
        if not shutil.which('pg_restore'):
            raise SystemExit('pg_restore não está instalado.')
        subprocess.run(['pg_restore', '--clean', '--if-exists', '--no-owner', '--dbname', DATABASE_URL, str(source)], check=True)
    else:
        with sqlite3.connect(source) as check:
            result = check.execute('PRAGMA integrity_check').fetchone()[0]
            if result != 'ok':
                raise SystemExit(f'Backup SQLite inválido: {result}')
        DB.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix='stokly-restore-', suffix='.sqlite3', dir=DB.parent, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            with sqlite3.connect(source) as src, sqlite3.connect(temp_path) as dst:
                src.backup(dst)
                if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('A cópia restaurada não passou no teste de integridade.')
            Path(str(DB) + '-wal').unlink(missing_ok=True)
            Path(str(DB) + '-shm').unlink(missing_ok=True)
            os.replace(temp_path, DB)
        finally:
            temp_path.unlink(missing_ok=True)
    print('Restauro concluído. Inicie novamente o Stokly.')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Uso: python restore.py caminho/para/backup')
    restore(Path(sys.argv[1]).expanduser().resolve())
