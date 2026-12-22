"""One-time, transactional migration of Stokly business data from SQLite to PostgreSQL.

Run with the application stopped and DATABASE_URL pointing at an empty PostgreSQL database:
    python migrate_sqlite_to_postgres.py
"""
import os, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE = Path(os.environ.get('STOKLY_DB', str(ROOT / 'data' / 'stokly.sqlite3')))
TARGET = os.environ.get('DATABASE_URL', '').strip()
if TARGET.startswith('postgres://'):
    TARGET = 'postgresql://' + TARGET[len('postgres://'):]

TABLES = [
    'companies', 'users', 'suppliers', 'items', 'products', 'recipes',
    'sales', 'sale_lines', 'sale_line_ingredients', 'sale_returns',
    'sale_return_lines', 'movements', 'lots', 'lot_allocations',
    'payments', 'audit', 'subscription_notices',
]
ID_TABLES = ['companies', 'users', 'suppliers', 'items', 'products', 'sales', 'sale_lines', 'sale_returns', 'sale_return_lines', 'movements', 'lots', 'payments', 'audit', 'subscription_notices']
EPHEMERAL = {'sessions', 'password_resets'}


def utc_datetime(value):
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace(' ', 'T'))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return value
    return value


def main():
    if not TARGET:
        raise SystemExit('Defina DATABASE_URL para a base PostgreSQL de destino.')
    if not SOURCE.is_file():
        raise SystemExit(f'Base SQLite não encontrada: {SOURCE}')
    if input(f'Migrar os dados de {SOURCE} para PostgreSQL? O destino deve estar vazio. Escreva MIGRAR: ').strip() != 'MIGRAR':
        raise SystemExit('Operação cancelada.')

    # Bring the source SQLite database up to the current schema first.
    os.environ['STOKLY_ADMIN_EMAIL'] = ''
    os.environ['STOKLY_ADMIN_PASSWORD'] = ''
    import app
    app.DATABASE_URL = ''
    app.DB = SOURCE
    app.init()

    # Initialise the target schema without creating a new super-admin.
    app.DATABASE_URL = TARGET
    app.init()

    import psycopg
    with sqlite3.connect(SOURCE) as source, psycopg.connect(TARGET) as target:
        source.row_factory = sqlite3.Row
        existing = target.execute('SELECT COUNT(*) FROM companies').fetchone()[0]
        existing_users = target.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        if existing or existing_users:
            raise SystemExit('A base PostgreSQL já contém empresas ou utilizadores. Migração cancelada para evitar misturar dados.')
        try:
            with target.transaction():
                for table in TABLES:
                    try:
                        records = source.execute(f'SELECT * FROM {table}').fetchall()
                    except sqlite3.OperationalError:
                        continue
                    if not records:
                        continue
                    columns = list(records[0].keys())
                    placeholders = ','.join(['%s'] * len(columns))
                    col_sql = ','.join(f'"{x}"' for x in columns)
                    query = f'INSERT INTO {table} ({col_sql}) VALUES ({placeholders})'
                    values = []
                    for record in records:
                        row = []
                        for col in columns:
                            value = record[col]
                            if col == 'created_at' and table not in ('sessions', 'password_resets'):
                                value = utc_datetime(value)
                            row.append(value)
                        values.append(tuple(row))
                    target.executemany(query, values)
                for table in ID_TABLES:
                    target.execute(
                        "SELECT setval(pg_get_serial_sequence(%s,'id'), GREATEST(COALESCE((SELECT MAX(id) FROM " + table + "),1),1), (SELECT COUNT(*)>0 FROM " + table + "))",
                        (table,),
                    )
        except Exception:
            raise
    print('Migração concluída. As sessões antigas não foram copiadas; todos os utilizadores devem iniciar sessão novamente.')
    print('Mantenha o ficheiro SQLite original e um backup até confirmar a aplicação em PostgreSQL.')


if __name__ == '__main__':
    main()
