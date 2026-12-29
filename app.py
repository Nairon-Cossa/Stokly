import calendar
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import smtplib
import sqlite3
import subprocess
import threading
import time
import zipfile
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("STOKLY_DB", str(ROOT / "data" / "stokly.sqlite3")))
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]

IS_VERCEL = bool(os.environ.get("VERCEL"))

SECURE = os.environ.get(
    "STOKLY_SECURE_COOKIE",
    "1" if IS_VERCEL else "0",
) == "1"

PUBLIC_SIGNUP = os.environ.get("STOKLY_PUBLIC_SIGNUP", "1") == "1"
SESSION_IDLE = int(os.environ.get("STOKLY_SESSION_IDLE_SECONDS", "1800"))
SESSION_ABSOLUTE = int(os.environ.get("STOKLY_SESSION_ABSOLUTE_SECONDS", "43200"))
GRACE_DAYS = int(os.environ.get("STOKLY_GRACE_DAYS", "5"))
TRUST_PROXY = os.environ.get("STOKLY_TRUST_PROXY", "0") == "1"

APP = FastAPI(title="Stokly", docs_url=None, redoc_url=None, openapi_url=None)
app = APP

UNITS = {"un", "kg", "g", "L", "ml", "cx", "pct"}

UNIT_GROUP = {
    "kg": ("mass", 1000),
    "g": ("mass", 1),
    "L": ("volume", 1000),
    "ml": ("volume", 1),
    "un": ("unit", 1),
    "cx": ("box", 1),
    "pct": ("percent", 1),
}

PAYMENTS = {
    "Numerário",
    "M-Pesa",
    "e-Mola",
    "Cartão",
    "Transferência",
    "Outro",
}

LIMIT = 10**8
RATE: dict[str, list[float]] = {}
RATE_LOCK = threading.Lock()
LOG = logging.getLogger("stokly")

PG_ID_TABLES = frozenset({
    "companies",
    "users",
    "suppliers",
    "items",
    "products",
    "sales",
    "movements",
    "payments",
    "audit",
    "lots",
    "sale_returns",
    "sale_return_lines",
    "subscription_notices",
})

TENANT_TABLES = frozenset({
    "items",
    "products",
    "suppliers",
    "users",
    "sales",
})


class HybridRow(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            vals = list(self.values())
            if key < 0 or key >= len(vals):
                raise KeyError(key)
            return vals[key]
        return super().__getitem__(key)


class PgCursor:
    def __init__(self, cur, prefetched=None):
        self.cur = cur
        self.prefetched = prefetched
        self.lastrowid = (prefetched or {}).get("id")

    def fetchone(self):
        if self.prefetched is not None:
            row = self.prefetched
            self.prefetched = None
            return HybridRow(row)

        row = self.cur.fetchone()
        return HybridRow(row) if row is not None else None

    def fetchall(self):
        out = []

        if self.prefetched is not None:
            out.append(HybridRow(self.prefetched))
            self.prefetched = None

        out.extend(HybridRow(x) for x in self.cur.fetchall())
        return out

    def __iter__(self):
        return iter(self.fetchall())


class PgConnection:
    def __init__(self, url):
        import psycopg
        from psycopg.rows import dict_row

        self.raw = psycopg.connect(url, row_factory=dict_row)
        self.psycopg = psycopg

    def _sql(self, q):
        q = re.sub(
            r"substr\(datetime\(([^,]+),'\+2 hours'\),1,7\)",
            r"to_char((\1 AT TIME ZONE 'Africa/Maputo'),'YYYY-MM')",
            q,
            flags=re.I,
        )

        q = re.sub(
            r"date\(([^,]+),'\+2 hours'\)",
            r"((\1) AT TIME ZONE 'Africa/Maputo')::date",
            q,
            flags=re.I,
        )

        q = re.sub(
            r"datetime\(([^,]+),'\+2 hours'\)",
            r"((\1) AT TIME ZONE 'Africa/Maputo')",
            q,
            flags=re.I,
        )

        return q.replace("?", "%s")

    def execute(self, q, args=()):
        sql = self._sql(q)

        table_match = re.match(
            r"\s*INSERT\s+INTO\s+([a-z_]+)",
            sql,
            re.I,
        )

        returning = bool(
            table_match
            and table_match.group(1).lower() in PG_ID_TABLES
            and " RETURNING " not in sql.upper()
        )

        if returning:
            sql = sql.rstrip().rstrip(";") + " RETURNING id"

        cur = self.raw.cursor()

        try:
            cur.execute(sql, args or ())
            prefetched = cur.fetchone() if returning else None
            return PgCursor(cur, prefetched)

        except self.psycopg.IntegrityError as e:
            raise sqlite3.IntegrityError(str(e)) from e

    def executemany(self, q, args):
        cur = self.raw.cursor()

        try:
            cur.executemany(self._sql(q), args)
            return PgCursor(cur)

        except self.psycopg.IntegrityError as e:
            raise sqlite3.IntegrityError(str(e)) from e

    def executescript(self, script):
        with self.raw.cursor() as cur:
            cur.execute(script)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


def fail(msg, status=400):
    raise HTTPException(status, msg)


def scalar(row):
    if row is None:
        return None
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]


def nowdate():
    return datetime.now(timezone(timedelta(hours=2))).date()


def is_postgres():
    return bool(DATABASE_URL)


def connect():
    if is_postgres():
        return PgConnection(DATABASE_URL)

    DB.parent.mkdir(parents=True, exist_ok=True)

    c = sqlite3.connect(
        DB,
        timeout=15,
        isolation_level=None,
    )

    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=15000")

    return c


@contextmanager
def db(write=False):
    c = connect()

    try:
        if is_postgres():
            c.execute("BEGIN")
        else:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")

        yield c
        c.commit()

    except BaseException:
        c.rollback()
        raise

    finally:
        c.close()


def _sqlite_migrations(c):
    for table, col, ddl in [
        ("sessions", "created_at", "INTEGER NOT NULL DEFAULT 0"),
        ("sessions", "last_seen", "INTEGER NOT NULL DEFAULT 0"),
        ("sales", "idempotency_key", "TEXT"),
        ("sales", "returned_total", "INTEGER NOT NULL DEFAULT 0"),
        ("sales", "returned_cost", "INTEGER NOT NULL DEFAULT 0"),
        ("sale_lines", "returned_qty", "INTEGER NOT NULL DEFAULT 0"),
    ]:
        cols = {
            r["name"]
            for r in c.execute(f"PRAGMA table_info({table})").fetchall()
        }

        if col not in cols:
            c.execute(
                f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"
            )

    if c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sale_returns'"
    ).fetchone():

        cols = {
            r["name"]
            for r in c.execute("PRAGMA table_info(sale_returns)").fetchall()
        }

        if "restocked" not in cols:
            c.execute(
                "ALTER TABLE sale_returns "
                "ADD COLUMN restocked INTEGER NOT NULL DEFAULT 0"
            )

    c.executescript(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_sales_idempotency
        ON sales(company_id,idempotency_key)
        WHERE idempotency_key IS NOT NULL;

        CREATE TABLE IF NOT EXISTS password_resets (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires INTEGER NOT NULL,
            created_at INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS sale_line_ingredients (
            sale_line_id INTEGER NOT NULL REFERENCES sale_lines(id),
            item_id INTEGER NOT NULL REFERENCES items(id),
            qty_per_unit INTEGER NOT NULL,
            unit_cost INTEGER NOT NULL,
            PRIMARY KEY(sale_line_id,item_id)
        );

        CREATE TABLE IF NOT EXISTS sale_returns (
            id INTEGER PRIMARY KEY,
            company_id INTEGER NOT NULL REFERENCES companies(id),
            sale_id INTEGER NOT NULL REFERENCES sales(id),
            user_id INTEGER NOT NULL REFERENCES users(id),
            reason TEXT NOT NULL,
            total INTEGER NOT NULL DEFAULT 0,
            cost INTEGER NOT NULL DEFAULT 0,
            restocked INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS sale_return_lines (
            id INTEGER PRIMARY KEY,
            return_id INTEGER NOT NULL REFERENCES sale_returns(id),
            sale_line_id INTEGER NOT NULL REFERENCES sale_lines(id),
            qty INTEGER NOT NULL,
            total INTEGER NOT NULL,
            cost INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS subscription_notices (
            id INTEGER PRIMARY KEY,
            company_id INTEGER NOT NULL REFERENCES companies(id),
            notice_date TEXT NOT NULL,
            kind TEXT NOT NULL,
            UNIQUE(company_id,notice_date,kind)
        );

        CREATE INDEX IF NOT EXISTS idx_resets_user
        ON password_resets(user_id,expires);
        """
    )


def init():
    c = connect()

    try:
        if is_postgres():
            c.executescript(
                (ROOT / "schema_postgres.sql").read_text()
            )
        else:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(
                (ROOT / "schema.sql").read_text()
            )
            _sqlite_migrations(c)

        c.execute(
            """
            INSERT INTO lots(company_id,item_id,qty)
            SELECT company_id,id,qty
            FROM items
            WHERE qty>0
            AND NOT EXISTS (
                SELECT 1
                FROM lots
                WHERE item_id=items.id
            )
            """
        )

        c.commit()

    except BaseException:
        c.rollback()
        raise

    finally:
        c.close()

    email = os.environ.get(
        "STOKLY_ADMIN_EMAIL",
        "",
    ).strip().lower()

    pw = os.environ.get("STOKLY_ADMIN_PASSWORD", "")

    if email and pw:
        with db(True) as c:
            if not c.execute(
                "SELECT id FROM users WHERE role='superadmin'"
            ).fetchone():

                c.execute(
                    """
                    INSERT INTO users(name,email,password,role)
                    VALUES(?,?,?,?)
                    """,
                    (
                        "Administrador Stokly",
                        email,
                        hashpw(pw),
                        "superadmin",
                    ),
                )


def hashpw(p):
    if len(p) < 10 or len(p) > 128:
        fail("A palavra-passe deve ter 10 a 128 caracteres.")

    salt = secrets.token_hex(16)

    digest = hashlib.scrypt(
        p.encode(),
        salt=bytes.fromhex(salt),
        n=16384,
        r=8,
        p=1,
    ).hex()

    return salt + ":" + digest


def checkpw(p, encoded):
    if len(p) > 128:
        return False

    try:
        s, h = encoded.split(":")

        return hmac.compare_digest(
            hashlib.scrypt(
                p.encode(),
                salt=bytes.fromhex(s),
                n=16384,
                r=8,
                p=1,
            ).hex(),
            h,
        )

    except (ValueError, TypeError):
        return False


def tokenhash(t):
    return hashlib.sha256(t.encode()).hexdigest()


def clean(v, maxlen=120):
    v = str(v or "").strip()

    if not v or len(v) > maxlen:
        fail("Preencha os campos obrigatórios correctamente.")

    return v


def emailcheck(v):
    v = clean(v, 254).lower()

    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", v):
        fail("E-mail inválido.")

    return v


def scaled(v, scale=1000, positive=False):
    try:
        d = Decimal(str(v).replace(",", "."))
        n = d * scale

        if (
            not n.is_finite()
            or n != n.to_integral_value()
            or n < 0
            or n > LIMIT
            or (positive and n == 0)
        ):
            raise ValueError()

        return int(n)

    except (ValueError, InvalidOperation, TypeError):
        fail(
            "Quantidade ou valor inválido (máximo de "
            + ("3" if scale == 1000 else "2")
            + " casas decimais)."
        )


def rounded(n, d):
    return int(
        (Decimal(n) / d).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP,
        )
    )


def convert_quantity(value, source, target, positive=False):
    if (
        source not in UNIT_GROUP
        or target not in UNIT_GROUP
        or UNIT_GROUP[source][0] != UNIT_GROUP[target][0]
    ):
        fail("Unidades incompatíveis. Utilize unidades da mesma categoria.")

    amount = (
        Decimal(str(value).replace(",", "."))
        * Decimal(UNIT_GROUP[source][1])
        / Decimal(UNIT_GROUP[target][1])
    )

    return scaled(amount, 1000, positive)


def convert_unit_cost(value, source, target):
    if (
        source not in UNIT_GROUP
        or target not in UNIT_GROUP
        or UNIT_GROUP[source][0] != UNIT_GROUP[target][0]
    ):
        fail("Unidades incompatíveis.")

    amount = (
        Decimal(str(value).replace(",", "."))
        * Decimal(UNIT_GROUP[target][1])
        / Decimal(UNIT_GROUP[source][1])
    )

    return scaled(amount, 100, False)


def rows(c, q, args=()):
    return [dict(r) for r in c.execute(q, args).fetchall()]


def audit(c, u, action, detail="", company=None):
    c.execute(
        """
        INSERT INTO audit(company_id,user_id,action,detail)
        VALUES(?,?,?,?)
        """,
        (
            company if company is not None else u["company_id"],
            u["id"],
            action,
            str(detail)[:500],
        ),
    )


def grace_until(until):
    if not until:
        return nowdate() - timedelta(days=1)
    try:
        return date.fromisoformat(str(until)[:10]) + timedelta(days=GRACE_DAYS)
    except ValueError:
        return nowdate() - timedelta(days=1)


def user(c, r, roles=None, allow_expired=False):
    t = r.cookies.get("stokly_session", "")
    th = tokenhash(t)
    stamp = int(time.time())

    u = c.execute(
        """
        SELECT
            u.*,
            co.name company,
            co.status,
            co.until_date,
            s.last_seen,
            s.created_at session_created
        FROM sessions s
        JOIN users u ON u.id=s.user_id
        LEFT JOIN companies co ON co.id=u.company_id
        WHERE s.token=?
        AND s.expires>?
        AND u.active=1
        """,
        (th, stamp),
    ).fetchone()

    if not u:
        fail("A sessão terminou. Inicie sessão novamente.", 401)

    u = dict(u)

    if (
        int(u["last_seen"] or 0) < stamp - SESSION_IDLE
        or int(u["session_created"] or 0) < stamp - SESSION_ABSOLUTE
    ):
        c.execute(
            "DELETE FROM sessions WHERE token=?",
            (th,),
        )
        fail(
            "A sessão expirou por inactividade. Inicie sessão novamente.",
            401,
        )

    c.execute(
        "UPDATE sessions SET last_seen=? WHERE token=?",
        (stamp, th),
    )

    if roles and u["role"] not in roles:
        fail("Não tem permissão.", 403)

    if u["role"] != "superadmin":
        past_grace = nowdate() > grace_until(u["until_date"])

        if past_grace and u["status"] != "suspended":
            c.execute(
                "UPDATE companies SET status='suspended' WHERE id=?",
                (u["company_id"],),
            )

            u["status"] = "suspended"

            c.execute(
                """
                INSERT INTO audit(company_id,user_id,action,detail)
                VALUES(?,?,'subscricao.suspensa',?)
                """,
                (
                    u["company_id"],
                    u["id"],
                    "Período de tolerância terminado",
                ),
            )

        if not allow_expired and (
            u["status"] == "suspended" or past_grace
        ):
            fail(
                "Subscrição inactiva. Contacte o administrador Stokly.",
                402,
            )

    return u


def tenant(c, table, id, u, active=False, lock=False):
    if table not in TENANT_TABLES:
        raise ValueError(f"Invalid table: {table}")

    sql = (
        f"SELECT * FROM {table} WHERE id=? AND company_id=?"
        + (" AND active=1" if active else "")
    )

    if lock and is_postgres():
        sql += " FOR UPDATE"

    row = c.execute(
        sql,
        (id, u["company_id"]),
    ).fetchone()

    if not row:
        fail("Registo não encontrado.", 404)

    return row


def session(c, u):
    stamp = int(time.time())
    t = secrets.token_urlsafe(48)
    expiry = stamp + SESSION_ABSOLUTE

    c.execute(
        "DELETE FROM sessions WHERE expires<=? OR last_seen<?",
        (stamp, stamp - SESSION_IDLE),
    )

    c.execute(
        """
        INSERT INTO sessions(token,user_id,expires,created_at,last_seen)
        VALUES(?,?,?,?,?)
        """,
        (
            tokenhash(t),
            u["id"],
            expiry,
            stamp,
            stamp,
        ),
    )

    res = JSONResponse({"ok": True})

    res.set_cookie(
        "stokly_session",
        t,
        httponly=True,
        secure=SECURE,
        samesite="strict",
        max_age=SESSION_ABSOLUTE,
        path="/",
        domain=None,
    )

    return res


def _client_ip(r: Request) -> str:
    if TRUST_PROXY:
        forwarded = r.headers.get("x-forwarded-for", "")

        if forwarded:
            return forwarded.split(",")[0].strip()

    return r.client.host if r.client else "unknown"


def limit(r):
    key = _client_ip(r)
    stamp = time.monotonic()

    with RATE_LOCK:
        if len(RATE) > 10000:
            RATE.clear()

        attempts = [
            x
            for x in RATE.get(key, [])
            if stamp - x < 300
        ]

        if len(attempts) >= 15:
            fail("Demasiadas tentativas. Tente mais tarde.", 429)

        RATE[key] = attempts + [stamp]


def mail_configured():
    return bool(
        os.environ.get("STOKLY_SMTP_HOST")
        and os.environ.get("STOKLY_MAIL_FROM")
    )


def send_mail(to, subject, body):
    if not mail_configured():
        LOG.warning(
            "SMTP não configurado; mensagem para %s não enviada.",
            to,
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ["STOKLY_MAIL_FROM"]
    msg["To"] = to
    msg.set_content(body)

    host = os.environ["STOKLY_SMTP_HOST"]
    port = int(os.environ.get("STOKLY_SMTP_PORT", "587"))

    with smtplib.SMTP(host, port, timeout=20) as server:
        if os.environ.get("STOKLY_SMTP_STARTTLS", "1") == "1":
            server.starttls()

        if os.environ.get("STOKLY_SMTP_USER"):
            server.login(
                os.environ["STOKLY_SMTP_USER"],
                os.environ.get("STOKLY_SMTP_PASSWORD", ""),
            )

        server.send_message(msg)

    return True


def reset_link(token):
    base = (
        os.environ.get("STOKLY_PUBLIC_URL")
        or os.environ.get("STOKLY_ORIGIN")
        or (
            "https://" + os.environ["VERCEL_URL"]
            if os.environ.get("VERCEL_URL")
            else "http://127.0.0.1:8000"
        )
    ).rstrip("/")

    return base + "/?reset=" + quote(token)


@APP.middleware("http")
async def security(r, call_next):
    if (
        r.method not in ("GET", "HEAD", "OPTIONS")
        and r.url.path.startswith("/api/")
    ):
        origin = r.headers.get("origin")
        allowed = os.environ.get("STOKLY_ORIGIN", "").rstrip("/")
        expected = allowed or f"{r.url.scheme}://{r.url.netloc}"

        if (
            r.headers.get("x-stokly-request") != "1"
            or (origin and origin != expected)
        ):
            return JSONResponse(
                {"detail": "Pedido não autorizado."},
                403,
            )

        try:
            if int(r.headers.get("content-length", "0")) > 6_000_000:
                return JSONResponse(
                    {"detail": "Ficheiro demasiado grande."},
                    413,
                )

        except ValueError:
            return JSONResponse(
                {"detail": "Pedido inválido."},
                400,
            )

    res = await call_next(r)

    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["Referrer-Policy"] = "same-origin"

    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'; "
        "form-action 'self'"
    )

    res.headers["Cache-Control"] = "no-store"

    return res


@APP.exception_handler(sqlite3.IntegrityError)
async def conflict(r, e):
    return JSONResponse(
        {
            "detail": (
                "Já existe um registo com esses dados "
                "ou a operação não é permitida."
            )
        },
        409,
    )


SCHEDULER = None


@APP.on_event("startup")
def start():
    global SCHEDULER

    init()

    # Vercel executa funções serverless.
    # Não iniciar processos de agendamento permanentes.
    if IS_VERCEL:
        LOG.info(
            "Stokly iniciado em ambiente Vercel. "
            "Tarefas agendadas serão executadas externamente."
        )
        return

    if (
        os.environ.get("STOKLY_DISABLE_SCHEDULER", "0") == "1"
        or SCHEDULER is not None
    ):
        return

    try:
        from apscheduler.schedulers.background import BackgroundScheduler

        SCHEDULER = BackgroundScheduler(
            timezone="Africa/Maputo"
        )

        SCHEDULER.add_job(
            daily_maintenance,
            "cron",
            hour=3,
            minute=15,
            id="stokly-maintenance",
            replace_existing=True,
        )

        SCHEDULER.add_job(
            daily_backup,
            "cron",
            hour=3,
            minute=45,
            id="stokly-backup",
            replace_existing=True,
        )

        SCHEDULER.start()

    except Exception as e:
        LOG.exception(
            "Não foi possível iniciar as tarefas agendadas: %s",
            e,
        )


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Model):
    email: str
    password: str


class Signup(Login):
    name: str
    company: str


class Password(Model):
    current: str
    new: str = Field(min_length=10, max_length=128)


class PasswordResetRequest(Model):
    email: str


class PasswordResetComplete(Model):
    token: str
    password: str = Field(min_length=10, max_length=128)


class Item(Model):
    sku: str
    name: str
    category: str = ""
    unit: str = "un"
    minimum: Decimal = 0
    cost: Decimal = 0
    opening: Decimal = 0


class RecipeLine(Model):
    item_id: int
    quantity: Decimal
    unit: str | None = None


class Product(Model):
    name: str
    price: Decimal
    recipe: list[RecipeLine] = Field(min_length=1, max_length=100)


class Supplier(Model):
    name: str
    phone: str = ""
    email: str = ""


class Move(Model):
    item_id: int
    kind: str
    quantity: Decimal
    reason: str = ""
    unit: str | None = None
    cost: Decimal | None = None
    supplier_id: int | None = None
    expiry: str | None = None


class SaleLine(Model):
    product_id: int
    quantity: int = Field(gt=0, le=10000)


class Sale(Model):
    lines: list[SaleLine] = Field(min_length=1, max_length=100)
    payment: str = "Numerário"
    idempotency_key: str = Field(min_length=16, max_length=100)


class SaleReturnLine(Model):
    sale_line_id: int
    quantity: int = Field(gt=0, le=10000)


class SaleReturn(Model):
    lines: list[SaleReturnLine] = Field(min_length=1, max_length=100)
    reason: str
    restock: bool = False


class Staff(Login):
    name: str


class Active(Model):
    active: bool


class Status(Model):
    status: str


class Payment(Model):
    amount: Decimal
    reference: str
    months: int = Field(ge=1, le=24)


class Reset(Model):
    password: str = Field(min_length=10, max_length=128)


class CompanyName(Model):
    name: str


@APP.get("/api/config")
def config():
    return {"signup": PUBLIC_SIGNUP}


@APP.post("/api/signup")
def signup(p: Signup, r: Request):
    if not PUBLIC_SIGNUP:
        fail("Registo público indisponível.", 403)

    limit(r)

    with db(True) as c:
        company = c.execute(
            """
            INSERT INTO companies(name,until_date)
            VALUES(?,?)
            """,
            (
                clean(p.company),
                (nowdate() + timedelta(days=3)).isoformat(),
            ),
        ).lastrowid

        uid = c.execute(
            """
            INSERT INTO users(company_id,name,email,password,role)
            VALUES(?,?,?,?,?)
            """,
            (
                company,
                clean(p.name),
                emailcheck(p.email),
                hashpw(p.password),
                "owner",
            ),
        ).lastrowid

        u = c.execute(
            "SELECT * FROM users WHERE id=?",
            (uid,),
        ).fetchone()

        audit(c, u, "empresa.criada")
        audit(c, u, "auth.login", "Registo inicial")

        return session(c, u)


@APP.post("/api/login")
def login(p: Login, r: Request):
    limit(r)

    with db(True) as c:
        u = c.execute(
            "SELECT * FROM users WHERE email=? AND active=1",
            (p.email.strip().lower(),),
        ).fetchone()

        if not u or not checkpw(p.password, u["password"]):
            fail("Credenciais inválidas.", 401)

        audit(
            c,
            u,
            "auth.login",
            r.headers.get("user-agent", "")[:160],
        )

        return session(c, u)


@APP.post("/api/logout")
def logout(r: Request):
    with db(True) as c:
        t = tokenhash(
            r.cookies.get("stokly_session", "")
        )

        row = c.execute(
            """
            SELECT u.*
            FROM sessions s
            JOIN users u ON u.id=s.user_id
            WHERE s.token=?
            """,
            (t,),
        ).fetchone()

        if row:
            audit(c, row, "auth.logout")

        c.execute(
            "DELETE FROM sessions WHERE token=?",
            (t,),
        )

    res = JSONResponse({"ok": True})
    res.delete_cookie("stokly_session", path="/")

    return res


@APP.get("/api/me")
def me(r: Request):
    with db() as c:
        u = user(c, r, allow_expired=True)

        until = (
            str(u["until_date"])[:10]
            if u["until_date"]
            else None
        )

        grace = grace_until(until).isoformat() if until else None

        return {
            k: u[k]
            for k in (
                "id",
                "name",
                "email",
                "role",
                "company",
                "status",
            )
        } | {
            "until_date": until,
            "grace_until": grace,
            "expired": (
                u["role"] != "superadmin"
                and (
                    u["status"] == "suspended"
                    or (grace is not None and nowdate() > date.fromisoformat(grace))
                )
            ),
            "session_idle_seconds": SESSION_IDLE,
        }


@APP.post("/api/password")
def password(p: Password, r: Request):
    with db(True) as c:
        u = user(c, r, allow_expired=True)

        if not checkpw(p.current, u["password"]):
            fail("Palavra-passe actual incorrecta.")

        c.execute(
            "UPDATE users SET password=? WHERE id=?",
            (hashpw(p.new), u["id"]),
        )

        c.execute(
            """
            DELETE FROM sessions
            WHERE user_id=? AND token<>?
            """,
            (
                u["id"],
                tokenhash(r.cookies.get("stokly_session", "")),
            ),
        )

        audit(c, u, "senha.alterada")

        return {"ok": True}


@APP.post("/api/password-reset/request")
def password_reset_request(p: PasswordResetRequest, r: Request):
    limit(r)

    email = p.email.strip().lower()
    token = None
    recipient = None

    with db(True) as c:
        u = c.execute(
            """
            SELECT id,email,name
            FROM users
            WHERE email=? AND active=1
            """,
            (email,),
        ).fetchone()

        if u:
            token = secrets.token_urlsafe(40)

            c.execute(
                "DELETE FROM password_resets WHERE user_id=?",
                (u["id"],),
            )

            c.execute(
                """
                INSERT INTO password_resets(token,user_id,expires,created_at)
                VALUES(?,?,?,?)
                """,
                (
                    tokenhash(token),
                    u["id"],
                    int(time.time()) + 1800,
                    int(time.time()),
                ),
            )

            recipient = u["email"]

    if token and recipient:
        link = reset_link(token)

        sent = send_mail(
            recipient,
            "Recuperação da palavra-passe Stokly",
            (
                f"Olá,\n\n"
                f"Recebemos um pedido para alterar a palavra-passe "
                f"da sua conta Stokly. Abra este link nos próximos "
                f"30 minutos:\n\n{link}\n\n"
                f"Se não pediu esta alteração, ignore esta mensagem."
            ),
        )

        if (
            not sent
            and os.environ.get(
                "STOKLY_RESET_TOKEN_IN_RESPONSE",
                "0",
            ) == "1"
        ):
            return {
                "message": "Se a conta existir, receberá instruções.",
                "development_token": token,
            }

    return {
        "message": (
            "Se existir uma conta activa com esse e-mail, "
            "receberá instruções para recuperar a palavra-passe."
        )
    }


@APP.post("/api/password-reset/complete")
def password_reset_complete(p: PasswordResetComplete, r: Request):
    with db(True) as c:
        reset = c.execute(
            """
            SELECT user_id
            FROM password_resets
            WHERE token=? AND expires>?
            """,
            (
                tokenhash(p.token),
                int(time.time()),
            ),
        ).fetchone()

        if not reset:
            fail(
                "O link expirou ou já foi utilizado. "
                "Peça uma nova recuperação.",
                400,
            )

        u = c.execute(
            "SELECT * FROM users WHERE id=? AND active=1",
            (reset["user_id"],),
        ).fetchone()

        if not u:
            fail("Conta indisponível.", 400)

        c.execute(
            "UPDATE users SET password=? WHERE id=?",
            (hashpw(p.password), u["id"]),
        )

        c.execute(
            "DELETE FROM sessions WHERE user_id=?",
            (u["id"],),
        )

        c.execute(
            "DELETE FROM password_resets WHERE user_id=?",
            (u["id"],),
        )

        audit(c, u, "senha.recuperada")

        return {"ok": True}


@APP.get("/api/items")
def items(r: Request):
    with db() as c:
        u = user(c, r, ("owner", "staff"))

        cols = (
            "id,sku,name,category,unit,qty,min_qty,active"
            + (",cost" if u["role"] == "owner" else "")
        )

        return rows(
            c,
            f"""
            SELECT {cols}
            FROM items
            WHERE company_id=?
            """
            + (" AND active=1" if u["role"] == "staff" else "")
            + " ORDER BY name",
            (u["company_id"],),
        )


def movement(
    c,
    u,
    it,
    kind,
    delta,
    reason="",
    cost=None,
    supplier=None,
    sale=None,
    expiry=None,
    restore=None,
):
    balance = it["qty"] + delta

    if balance < 0:
        fail("Stock insuficiente: " + it["name"] + ".", 409)

    if balance > LIMIT:
        fail("Quantidade máxima excedida.")

    current = it["cost"]
    applied = current if cost is None else cost
    newcost = current

    if kind in ("purchase", "return") and delta > 0:
        newcost = rounded(
            it["qty"] * current + delta * applied,
            balance,
        )

    c.execute(
        "UPDATE items SET qty=?,cost=? WHERE id=?",
        (balance, newcost, it["id"]),
    )

    mid = c.execute(
        """
        INSERT INTO movements(
            company_id,item_id,user_id,kind,delta,balance,
            unit_cost,reason,supplier_id,sale_id
        )
        VALUES(?,?,?,?,?,?,?,?,?,?)
        """,
        (
            u["company_id"],
            it["id"],
            u["id"],
            kind,
            delta,
            balance,
            applied,
            reason[:500],
            supplier,
            sale,
        ),
    ).lastrowid

    if delta > 0:
        if restore is not None:
            allocations = rows(
                c,
                """
                SELECT lot_id,qty
                FROM lot_allocations
                WHERE movement_id=?
                """,
                (restore,),
            )

            if sum(a["qty"] for a in allocations) != delta:
                fail("Não foi possível restaurar os lotes.", 409)

            for a in allocations:
                c.execute(
                    "UPDATE lots SET qty=qty+? WHERE id=?",
                    (a["qty"], a["lot_id"]),
                )

        else:
            c.execute(
                """
                INSERT INTO lots(company_id,item_id,qty,expiry)
                VALUES(?,?,?,?)
                """,
                (
                    u["company_id"],
                    it["id"],
                    delta,
                    expiry,
                ),
            )

    elif delta < 0:
        remaining = -delta

        lots = rows(
            c,
            """
            SELECT *
            FROM lots
            WHERE item_id=? AND company_id=? AND qty>0
            """
            + (
                " AND (expiry IS NULL OR expiry>=?)"
                if kind == "sale"
                else ""
            )
            + " ORDER BY expiry IS NULL,expiry,id",
            (
                (it["id"], u["company_id"], nowdate().isoformat())
                if kind == "sale"
                else (it["id"], u["company_id"])
            ),
        )

        for lot in lots:
            take = min(remaining, lot["qty"])

            c.execute(
                "UPDATE lots SET qty=qty-? WHERE id=?",
                (take, lot["id"]),
            )

            c.execute(
                "INSERT INTO lot_allocations VALUES(?,?,?)",
                (mid, lot["id"], take),
            )

            remaining -= take

            if not remaining:
                break

        if remaining:
            fail(
                "Stock válido insuficiente: " + it["name"] + ".",
                409,
            )


def newitem(c, u, p):
    if p.unit not in UNITS:
        fail("Unidade inválida.")

    q = scaled(p.opening)
    cost = scaled(p.cost, 100)
    sku = clean(p.sku, 60).upper()

    id = c.execute(
        """
        INSERT INTO items(
            company_id,sku,name,category,unit,min_qty,cost
        )
        VALUES(?,?,?,?,?,?,?)
        """,
        (
            u["company_id"],
            sku,
            clean(p.name),
            p.category.strip()[:120],
            p.unit,
            scaled(p.minimum),
            cost,
        ),
    ).lastrowid

    if q:
        movement(
            c,
            u,
            tenant(c, "items", id, u, lock=True),
            "opening",
            q,
            "Stock inicial",
        )

    audit(c, u, "artigo.criado", sku)

    return id


@APP.post("/api/items")
def create_item(p: Item, r: Request):
    with db(True) as c:
        return {
            "id": newitem(
                c,
                user(c, r, ("owner",)),
                p,
            )
        }


@APP.put("/api/items/{id}")
def edit_item(id: int, p: Item, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))
        it = tenant(c, "items", id, u, lock=True)

        if p.unit not in UNITS or (
            p.unit != it["unit"]
            and (
                it["qty"]
                or c.execute(
                    "SELECT 1 FROM recipes WHERE item_id=?",
                    (id,),
                ).fetchone()
                or c.execute(
                    "SELECT 1 FROM movements WHERE item_id=?",
                    (id,),
                ).fetchone()
            )
        ):
            fail(
                "Não pode alterar a unidade de um artigo "
                "com histórico ou receitas."
            )

        if p.opening:
            fail("Use movimentos para ajustar o stock.")

        c.execute(
            """
            UPDATE items
            SET sku=?,name=?,category=?,unit=?,min_qty=?,cost=?
            WHERE id=?
            """,
            (
                clean(p.sku, 60).upper(),
                clean(p.name),
                p.category[:120],
                p.unit,
                scaled(p.minimum),
                scaled(p.cost, 100),
                id,
            ),
        )

        audit(c, u, "artigo.editado", id)

        return {"ok": True}


@APP.patch("/api/items/{id}")
def item_active(id: int, p: Active, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))
        it = tenant(c, "items", id, u, lock=True)

        if not p.active and (
            it["qty"]
            or c.execute(
                """
                SELECT 1
                FROM recipes r
                JOIN products p ON p.id=r.product_id
                WHERE r.item_id=? AND p.active=1
                """,
                (id,),
            ).fetchone()
        ):
            fail(
                "Esvazie o stock e retire o artigo "
                "das receitas activas antes de arquivar."
            )

        c.execute(
            "UPDATE items SET active=? WHERE id=?",
            (int(p.active), id),
        )

        audit(c, u, "artigo.estado", id)

        return {"ok": True}


@APP.get("/api/products")
def products(r: Request):
    with db() as c:
        u = user(c, r, ("owner", "staff"))

        ps = rows(
            c,
            """
            SELECT id,name,price,active
            FROM products
            WHERE company_id=?
            """
            + (" AND active=1" if u["role"] == "staff" else "")
            + " ORDER BY name",
            (u["company_id"],),
        )

        if u["role"] == "owner":
            for p in ps:
                p["recipe"] = rows(
                    c,
                    """
                    SELECT r.item_id,r.qty,i.name,i.unit,i.cost
                    FROM recipes r
                    JOIN items i ON i.id=r.item_id
                    WHERE r.product_id=?
                    """,
                    (p["id"],),
                )

                p["cost"] = sum(
                    rounded(x["qty"] * x["cost"], 1000)
                    for x in p["recipe"]
                )

        return ps


def saveproduct(c, u, p, id=None):
    seen = set()
    recipe = []

    for x in p.recipe:
        if x.item_id in seen:
            fail("Ingrediente repetido.")

        seen.add(x.item_id)

        item = tenant(
            c,
            "items",
            x.item_id,
            u,
            True,
        )

        source = x.unit or item["unit"]

        recipe.append(
            (
                x.item_id,
                convert_quantity(
                    x.quantity,
                    source,
                    item["unit"],
                    positive=True,
                ),
            )
        )

    if id is None:
        id = c.execute(
            """
            INSERT INTO products(company_id,name,price)
            VALUES(?,?,?)
            """,
            (
                u["company_id"],
                clean(p.name),
                scaled(p.price, 100),
            ),
        ).lastrowid

    else:
        tenant(c, "products", id, u, lock=True)

        c.execute(
            "UPDATE products SET name=?,price=? WHERE id=?",
            (
                clean(p.name),
                scaled(p.price, 100),
                id,
            ),
        )

        c.execute(
            "DELETE FROM recipes WHERE product_id=?",
            (id,),
        )

    c.executemany(
        "INSERT INTO recipes VALUES(?,?,?)",
        [
            (id, item_id, quantity)
            for item_id, quantity in recipe
        ],
    )

    audit(c, u, "produto.guardado", id)

    return {"id": id}


@APP.post("/api/products")
def addproduct(p: Product, r: Request):
    with db(True) as c:
        return saveproduct(
            c,
            user(c, r, ("owner",)),
            p,
        )


@APP.put("/api/products/{id}")
def editproduct(id: int, p: Product, r: Request):
    with db(True) as c:
        return saveproduct(
            c,
            user(c, r, ("owner",)),
            p,
            id,
        )


@APP.patch("/api/products/{id}")
def productactive(id: int, p: Active, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))

        tenant(c, "products", id, u, lock=True)

        if p.active and c.execute(
            """
            SELECT 1
            FROM recipes r
            JOIN items i ON i.id=r.item_id
            WHERE r.product_id=? AND i.active=0
            """,
            (id,),
        ).fetchone():
            fail("A receita contém artigos arquivados.")

        c.execute(
            "UPDATE products SET active=? WHERE id=?",
            (int(p.active), id),
        )

        audit(c, u, "produto.estado", id)

        return {"ok": True}


@APP.get("/api/suppliers")
def suppliers(r: Request):
    with db() as c:
        return rows(
            c,
            """
            SELECT *
            FROM suppliers
            WHERE company_id=?
            ORDER BY name
            """,
            (
                user(c, r, ("owner",))["company_id"],
            ),
        )


@APP.post("/api/suppliers")
def addsupplier(p: Supplier, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))

        id = c.execute(
            """
            INSERT INTO suppliers(company_id,name,phone,email)
            VALUES(?,?,?,?)
            """,
            (
                u["company_id"],
                clean(p.name),
                p.phone[:80],
                p.email[:254],
            ),
        ).lastrowid

        audit(c, u, "fornecedor.criado", id)

        return {"id": id}


@APP.put("/api/suppliers/{id}")
def editsupplier(id: int, p: Supplier, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))

        tenant(c, "suppliers", id, u, lock=True)

        c.execute(
            """
            UPDATE suppliers
            SET name=?,phone=?,email=?
            WHERE id=?
            """,
            (
                clean(p.name),
                p.phone[:80],
                p.email[:254],
                id,
            ),
        )

        audit(c, u, "fornecedor.editado", id)

        return {"ok": True}


@APP.post("/api/movements")
def move(p: Move, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner", "staff"))

        it = tenant(
            c,
            "items",
            p.item_id,
            u,
            True,
            lock=True,
        )

        if p.kind not in ("purchase", "waste", "count"):
            fail("Movimento inválido.")

        if u["role"] == "staff" and p.kind != "waste":
            fail(
                "Apenas o patrão pode registar compras "
                "e ajustar inventário.",
                403,
            )

        input_unit = p.unit or it["unit"]

        q = convert_quantity(
            p.quantity,
            input_unit,
            it["unit"],
            positive=p.kind != "count",
        )

        reason = clean(p.reason, 500)

        if p.kind == "purchase":
            if p.cost is None:
                fail("Indique o custo unitário.")

            if p.supplier_id is not None:
                tenant(
                    c,
                    "suppliers",
                    p.supplier_id,
                    u,
                    True,
                )

            expiry = None

            if p.expiry:
                try:
                    expiry = date.fromisoformat(p.expiry).isoformat()
                except ValueError:
                    fail("Data de validade inválida.")

                if expiry < nowdate().isoformat():
                    fail(
                        "Não registe mercadoria já expirada "
                        "como compra."
                    )

            unit_cost = convert_unit_cost(
                p.cost,
                input_unit,
                it["unit"],
            )

            movement(
                c,
                u,
                it,
                "purchase",
                q,
                reason,
                unit_cost,
                p.supplier_id,
                expiry=expiry,
            )

        else:
            if (
                p.cost is not None
                or p.supplier_id is not None
                or p.expiry
            ):
                fail("Campos não permitidos.")

            delta = (
                -q
                if p.kind == "waste"
                else q - it["qty"]
            )

            movement(
                c,
                u,
                it,
                p.kind,
                delta,
                reason,
            )

        audit(c, u, "stock." + p.kind, it["sku"])

        return {"ok": True}


@APP.get("/api/movements")
def moves(
    r: Request,
    start: str | None = None,
    end: str | None = None,
    kind: str | None = None,
    item_id: int | None = None,
    page: int = 1,
    page_size: int = 200,
):
    if page < 1 or page_size < 1 or page_size > 500:
        fail("Paginação inválida.")

    with db() as c:
        u = user(c, r, ("owner", "staff"))

        cols = (
            "m.id,m.kind,m.delta,m.balance,m.reason,m.created_at,"
            "i.name,i.unit,u.name operator"
            + (
                ",m.unit_cost,s.name supplier"
                if u["role"] == "owner"
                else ""
            )
        )

        where = " WHERE m.company_id=?"
        args = [u["company_id"]]

        if u["role"] == "staff":
            where += " AND m.user_id=?"
            args.append(u["id"])

        if start or end:
            a, b = history_period(
                start or "2000-01-01",
                end or nowdate().isoformat(),
            )

            where += (
                " AND date(m.created_at,'+2 hours') BETWEEN ? AND ?"
            )

            args.extend([a, b])

        if kind:
            if kind not in (
                "opening",
                "purchase",
                "sale",
                "waste",
                "count",
                "return",
            ):
                fail("Tipo de movimento inválido.")

            where += " AND m.kind=?"
            args.append(kind)

        if item_id is not None:
            tenant(c, "items", item_id, u)
            where += " AND m.item_id=?"
            args.append(item_id)

        args.extend([
            page_size,
            (page - 1) * page_size,
        ])

        return rows(
            c,
            f"""
            SELECT {cols}
            FROM movements m
            JOIN items i ON i.id=m.item_id
            JOIN users u ON u.id=m.user_id
            LEFT JOIN suppliers s ON s.id=m.supplier_id
            {where}
            ORDER BY m.id DESC
            LIMIT ? OFFSET ?
            """,
            args,
        )


@APP.post("/api/sales")
def sale(p: Sale, r: Request):
    if p.payment not in PAYMENTS:
        fail("Pagamento inválido.")

    with db(True) as c:
        u = user(c, r, ("owner", "staff"))
        key = clean(p.idempotency_key, 100)

        old = c.execute(
            """
            SELECT id,total
            FROM sales
            WHERE company_id=? AND idempotency_key=?
            """,
            (
                u["company_id"],
                key,
            ),
        ).fetchone()

        if old:
            return {
                "id": old["id"],
                "total": old["total"],
                "duplicate": True,
            }

        need = defaultdict(int)
        lines = []
        total = 0
        cost = 0
        seen = set()

        for line in p.lines:
            if line.product_id in seen:
                fail("Produto repetido na venda.")

            seen.add(line.product_id)

            pr = tenant(
                c,
                "products",
                line.product_id,
                u,
                True,
            )

            recipe = rows(
                c,
                """
                SELECT r.item_id,r.qty,i.cost,i.active
                FROM recipes r
                JOIN items i ON i.id=r.item_id
                WHERE r.product_id=?
                """,
                (pr["id"],),
            )

            if not recipe or any(not x["active"] for x in recipe):
                fail("Receita indisponível: " + pr["name"])

            lc = 0

            for x in recipe:
                q = x["qty"] * line.quantity
                need[x["item_id"]] += q
                lc += rounded(
                    q * x["cost"],
                    1000,
                )

            total += pr["price"] * line.quantity
            cost += lc

            lines.append(
                (
                    pr["id"],
                    pr["name"],
                    line.quantity,
                    pr["price"],
                    lc,
                    recipe,
                )
            )

        locked_items = {}

        for item_id in sorted(need):
            it = tenant(
                c,
                "items",
                item_id,
                u,
                True,
                lock=True,
            )

            if it["qty"] < need[item_id]:
                fail(
                    "Stock insuficiente: " + it["name"],
                    409,
                )

            locked_items[item_id] = it

        sid = c.execute(
            """
            INSERT INTO sales(
                company_id,user_id,total,cost,payment,idempotency_key
            )
            VALUES(?,?,?,?,?,?)
            """,
            (
                u["company_id"],
                u["id"],
                total,
                cost,
                p.payment,
                key,
            ),
        ).lastrowid

        for (
            product_id,
            name,
            quantity,
            price,
            line_cost,
            recipe,
        ) in lines:

            line_id = c.execute(
                """
                INSERT INTO sale_lines(
                    sale_id,product_id,name,qty,price,cost
                )
                VALUES(?,?,?,?,?,?)
                """,
                (
                    sid,
                    product_id,
                    name,
                    quantity,
                    price,
                    line_cost,
                ),
            ).lastrowid

            c.executemany(
                """
                INSERT INTO sale_line_ingredients(
                    sale_line_id,item_id,qty_per_unit,unit_cost
                )
                VALUES(?,?,?,?)
                """,
                [
                    (
                        line_id,
                        x["item_id"],
                        x["qty"],
                        x["cost"],
                    )
                    for x in recipe
                ],
            )

        for item_id in sorted(need):
            movement(
                c,
                u,
                locked_items[item_id],
                "sale",
                -need[item_id],
                "Venda #" + str(sid),
                sale=sid,
            )

        audit(c, u, "venda.criada", sid)

        return {
            "id": sid,
            "total": total,
            "duplicate": False,
        }


@APP.get("/api/sales")
def sales(r: Request):
    with db() as c:
        u = user(c, r, ("owner", "staff"))
        is_owner = u["role"] == "owner"

        result = rows(
            c,
            """
            SELECT
                s.id,s.total,s.payment,s.created_at,
                s.reversed,s.returned_total,
                u.name operator
            """
            + (
                ",s.cost,s.returned_cost"
                if is_owner
                else ""
            )
            + """
            FROM sales s
            JOIN users u ON u.id=s.user_id
            WHERE s.company_id=?
            """
            + ("" if is_owner else " AND s.user_id=?")
            + " ORDER BY s.id DESC LIMIT 500",
            (
                (u["company_id"],)
                if is_owner
                else (u["company_id"], u["id"])
            ),
        )

        for sale_row in result:
            sale_row["net_total"] = (
                sale_row["total"] - sale_row["returned_total"]
            )

            sale_row["lines"] = rows(
                c,
                """
                SELECT id,name,qty,price,returned_qty
                """
                + (",cost" if is_owner else "")
                + " FROM sale_lines WHERE sale_id=?",
                (sale_row["id"],),
            )

        return result


def apply_sale_return(
    c,
    u,
    sale_id,
    return_lines,
    reason,
    full=False,
    restock=False,
):
    sale_row = tenant(
        c,
        "sales",
        sale_id,
        u,
        lock=True,
    )

    if sale_row["reversed"]:
        fail("Venda já anulada.", 409)

    selected = []
    total = 0
    cost = 0
    seen_lines = set()

    for line in return_lines:
        if line.sale_line_id in seen_lines:
            fail("Linha de venda repetida no pedido de devolução.")

        seen_lines.add(line.sale_line_id)

        sl = c.execute(
            """
            SELECT *
            FROM sale_lines
            WHERE id=? AND sale_id=?
            """,
            (
                line.sale_line_id,
                sale_id,
            ),
        ).fetchone()

        if not sl:
            fail("Linha de venda não encontrada.", 404)

        remaining = sl["qty"] - sl["returned_qty"]

        if line.quantity > remaining:
            fail(
                "A quantidade devolvida excede "
                "a quantidade ainda não devolvida.",
                409,
            )

        ingredients = rows(
            c,
            """
            SELECT item_id,qty_per_unit,unit_cost
            FROM sale_line_ingredients
            WHERE sale_line_id=?
            """,
            (sl["id"],),
        )

        if not ingredients:
            fail(
                "Esta venda antiga não tem composição guardada "
                "para devolução parcial. Contacte o suporte.",
                409,
            )

        line_total = sl["price"] * line.quantity

        line_cost = (
            rounded(
                sl["cost"] * (
                    sl["returned_qty"] + line.quantity
                ),
                sl["qty"],
            )
            - rounded(
                sl["cost"] * sl["returned_qty"],
                sl["qty"],
            )
        )

        selected.append(
            (
                sl,
                line.quantity,
                line_total,
                line_cost,
                ingredients,
            )
        )

        total += line_total
        cost += line_cost

    rid = c.execute(
        """
        INSERT INTO sale_returns(
            company_id,sale_id,user_id,reason,total,cost,restocked
        )
        VALUES(?,?,?,?,?,?,?)
        """,
        (
            u["company_id"],
            sale_id,
            u["id"],
            clean(reason, 500),
            total,
            cost,
            int(restock),
        ),
    ).lastrowid

    for (
        sl,
        quantity,
        line_total,
        line_cost,
        ingredients,
    ) in selected:

        c.execute(
            """
            INSERT INTO sale_return_lines(
                return_id,sale_line_id,qty,total,cost
            )
            VALUES(?,?,?,?,?)
            """,
            (
                rid,
                sl["id"],
                quantity,
                line_total,
                line_cost,
            ),
        )

        c.execute(
            """
            UPDATE sale_lines
            SET returned_qty=returned_qty+?
            WHERE id=?
            """,
            (
                quantity,
                sl["id"],
            ),
        )

        if restock:
            for ing in ingredients:
                q = ing["qty_per_unit"] * quantity

                it = tenant(
                    c,
                    "items",
                    ing["item_id"],
                    u,
                    lock=True,
                )

                movement(
                    c,
                    u,
                    it,
                    "return",
                    q,
                    "Devolução venda #" + str(sale_id),
                    ing["unit_cost"],
                    sale=sale_id,
                )

    new_returned_total = sale_row["returned_total"] + total

    new_returned_cost = (
        sale_row["returned_cost"]
        + (cost if restock else 0)
    )

    all_lines = (
        scalar(
            c.execute(
                """
                SELECT COUNT(*) AS n
                FROM sale_lines
                WHERE sale_id=? AND returned_qty<qty
                """,
                (sale_id,),
            ).fetchone()
        ) == 0
    )

    c.execute(
        """
        UPDATE sales
        SET returned_total=?,returned_cost=?,reversed=?
        WHERE id=?
        """,
        (
            new_returned_total,
            new_returned_cost,
            int(full),
            sale_id,
        ),
    )

    audit(
        c,
        u,
        "venda.devolvida" if not full else "venda.anulada",
        (
            f"Venda #{sale_id}; devolução #{rid}; "
            f"{clean(reason, 500)}"
        ),
    )

    return {
        "ok": True,
        "return_id": rid,
        "returned_total": total,
        "sale_closed": bool(full or all_lines),
        "stock_replenished": bool(restock),
    }


@APP.post("/api/sales/{id}/return")
def return_sale(id: int, p: SaleReturn, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))

        return apply_sale_return(
            c,
            u,
            id,
            p.lines,
            p.reason,
            restock=p.restock,
        )


@APP.post("/api/sales/{id}/reverse")
def reverse(id: int, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))

        s = tenant(
            c,
            "sales",
            id,
            u,
            lock=True,
        )

        if s["reversed"]:
            fail("Venda já anulada.", 409)

        lines = rows(
            c,
            "SELECT * FROM sale_lines WHERE sale_id=?",
            (id,),
        )

        if not lines or any(x["returned_qty"] for x in lines):
            fail(
                "Esta venda já tem devoluções parciais. "
                "Registe as quantidades restantes como devolução.",
                409,
            )

        sale_moves = rows(
            c,
            """
            SELECT *
            FROM movements
            WHERE company_id=? AND sale_id=? AND kind='sale'
            """,
            (
                u["company_id"],
                id,
            ),
        )

        for m in sale_moves:
            it = tenant(
                c,
                "items",
                m["item_id"],
                u,
                lock=True,
            )

            movement(
                c,
                u,
                it,
                "return",
                -m["delta"],
                "Anulação #" + str(id),
                m["unit_cost"],
                sale=id,
                restore=m["id"],
            )

        rid = c.execute(
            """
            INSERT INTO sale_returns(
                company_id,sale_id,user_id,reason,total,cost,restocked
            )
            VALUES(?,?,?,?,?,?,1)
            """,
            (
                u["company_id"],
                id,
                u["id"],
                "Anulação total da venda",
                s["total"],
                s["cost"],
            ),
        ).lastrowid

        for line in lines:
            c.execute(
                """
                INSERT INTO sale_return_lines(
                    return_id,sale_line_id,qty,total,cost
                )
                VALUES(?,?,?,?,?)
                """,
                (
                    rid,
                    line["id"],
                    line["qty"],
                    line["price"] * line["qty"],
                    line["cost"],
                ),
            )

        c.execute(
            """
            UPDATE sale_lines
            SET returned_qty=qty
            WHERE sale_id=?
            """,
            (id,),
        )

        c.execute(
            """
            UPDATE sales
            SET reversed=1,returned_total=total,returned_cost=cost
            WHERE id=?
            """,
            (id,),
        )

        audit(c, u, "venda.anulada", id)

        return {"ok": True}


@APP.get("/api/dashboard")
def dashboard(r: Request):
    with db() as c:
        u = user(c, r, ("owner", "staff"))
        cid = u["company_id"]

        start = nowdate().isoformat()
        month = start[:7]

        base = c.execute(
            """
            SELECT
                COUNT(*) AS n,
                COALESCE(
                    SUM(CASE WHEN qty<=min_qty THEN 1 ELSE 0 END),
                    0
                ) AS low
            FROM items
            WHERE company_id=? AND active=1
            """,
            (cid,),
        ).fetchone()

        out = dict(base)

        out["expiring"] = rows(
            c,
            """
            SELECT i.name,i.unit,l.qty,l.expiry
            FROM lots l
            JOIN items i ON i.id=l.item_id
            WHERE l.company_id=?
            AND l.qty>0
            AND l.expiry<=?
            ORDER BY l.expiry
            LIMIT 50
            """,
            (
                cid,
                (nowdate() + timedelta(days=7)).isoformat(),
            ),
        )

        out["low_items"] = rows(
            c,
            """
            SELECT name,qty,min_qty,unit
            FROM items
            WHERE company_id=? AND active=1 AND qty<=min_qty
            ORDER BY qty
            LIMIT 30
            """,
            (cid,),
        )

        if u["role"] == "staff":
            out["my_sales"] = scalar(
                c.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM sales
                    WHERE company_id=?
                    AND user_id=?
                    AND reversed=0
                    AND date(created_at,'+2 hours')=?
                    """,
                    (
                        cid,
                        u["id"],
                        start,
                    ),
                ).fetchone()
            )

            return out

        out["stock_value"] = rounded(
            scalar(
                c.execute(
                    """
                    SELECT COALESCE(SUM(qty*cost),0) AS val
                    FROM items
                    WHERE company_id=? AND active=1
                    """,
                    (cid,),
                ).fetchone()
            ),
            1000,
        )

        out.update(
            dict(
                c.execute(
                    """
                    SELECT
                        COALESCE(SUM(total-returned_total),0) revenue,
                        COALESCE(SUM(cost-returned_cost),0) cogs,
                        COALESCE(
                            SUM(
                                CASE WHEN total>returned_total
                                THEN 1 ELSE 0 END
                            ),
                            0
                        ) sales_count
                    FROM sales
                    WHERE company_id=?
                    AND substr(datetime(created_at,'+2 hours'),1,7)=?
                    """,
                    (
                        cid,
                        month,
                    ),
                ).fetchone()
            )
        )

        out["waste"] = rounded(
            scalar(
                c.execute(
                    """
                    SELECT COALESCE(SUM(-delta*unit_cost),0) AS val
                    FROM movements
                    WHERE company_id=?
                    AND kind='waste'
                    AND substr(datetime(created_at,'+2 hours'),1,7)=?
                    """,
                    (
                        cid,
                        month,
                    ),
                ).fetchone()
            ),
            1000,
        )

        out["daily"] = rows(
            c,
            """
            SELECT
                date(created_at,'+2 hours') day,
                SUM(total-returned_total) revenue
            FROM sales
            WHERE company_id=?
            AND date(created_at,'+2 hours')>=?
            GROUP BY day
            ORDER BY day
            """,
            (
                cid,
                (nowdate() - timedelta(days=6)).isoformat(),
            ),
        )

        return out


def period(start, end):
    try:
        a = date.fromisoformat(start)
        b = date.fromisoformat(end)

        if b < a or (b - a).days > 366:
            raise ValueError()

    except ValueError:
        fail("Seleccione um período válido de até 366 dias.")

    return a.isoformat(), b.isoformat()


def history_period(start, end):
    try:
        a = date.fromisoformat(start)
        b = date.fromisoformat(end)

        if b < a:
            raise ValueError()

    except ValueError:
        fail("Seleccione um intervalo de datas válido.")

    return a.isoformat(), b.isoformat()


def report(c, u, start, end):
    a, b = period(start, end)
    cid = u["company_id"]
    args = (cid, a, b)

    s = dict(
        c.execute(
            """
            SELECT
                COALESCE(
                    SUM(
                        CASE WHEN total>returned_total
                        THEN 1 ELSE 0 END
                    ),
                    0
                ) sales_count,
                COALESCE(SUM(total-returned_total),0) revenue,
                COALESCE(SUM(cost-returned_cost),0) cogs
            FROM sales
            WHERE company_id=?
            AND date(created_at,'+2 hours') BETWEEN ? AND ?
            """,
            args,
        ).fetchone()
    )

    s["margin"] = s["revenue"] - s["cogs"]

    s["waste"] = rounded(
        scalar(
            c.execute(
                """
                SELECT COALESCE(SUM(-delta*unit_cost),0) AS val
                FROM movements
                WHERE company_id=?
                AND kind='waste'
                AND date(created_at,'+2 hours') BETWEEN ? AND ?
                """,
                args,
            ).fetchone()
        ),
        1000,
    )

    s["purchases"] = rounded(
        scalar(
            c.execute(
                """
                SELECT COALESCE(SUM(delta*unit_cost),0) AS val
                FROM movements
                WHERE company_id=?
                AND kind='purchase'
                AND date(created_at,'+2 hours') BETWEEN ? AND ?
                """,
                args,
            ).fetchone()
        ),
        1000,
    )

    s["products"] = rows(
        c,
        """
        SELECT
            l.name,
            SUM(l.qty-l.returned_qty) quantity,
            SUM(l.price*(l.qty-l.returned_qty)) revenue,
            SUM(
                l.cost-COALESCE(
                    (
                        SELECT SUM(rl.cost)
                        FROM sale_return_lines rl
                        JOIN sale_returns sr ON sr.id=rl.return_id
                        AND sr.restocked=1
                        WHERE rl.sale_line_id=l.id
                    ),
                    0
                )
            ) cost
        FROM sale_lines l
        JOIN sales s ON s.id=l.sale_id
        WHERE s.company_id=?
        AND date(s.created_at,'+2 hours') BETWEEN ? AND ?
        GROUP BY l.product_id,l.name
        ORDER BY revenue DESC
        """,
        args,
    )

    s["payments"] = rows(
        c,
        """
        SELECT payment,SUM(total-returned_total) total
        FROM sales
        WHERE company_id=?
        AND date(created_at,'+2 hours') BETWEEN ? AND ?
        GROUP BY payment
        """,
        args,
    )

    s["consumption"] = rows(
        c,
        """
        SELECT
            i.name,
            i.unit,
            SUM(-m.delta) quantity
        FROM movements m
        JOIN items i ON i.id=m.item_id
        JOIN sales s ON s.id=m.sale_id
        WHERE m.company_id=?
        AND m.kind IN ('sale','return')
        AND date(m.created_at,'+2 hours') BETWEEN ? AND ?
        GROUP BY i.id
        ORDER BY i.name
        """,
        args,
    )

    return s


@APP.get("/api/reports")
def reports(r: Request, start: str, end: str):
    with db() as c:
        return report(
            c,
            user(c, r, ("owner",)),
            start,
            end,
        )


@APP.get("/api/audit")
def audits(r: Request):
    with db() as c:
        u = user(c, r, ("owner",))

        return rows(
            c,
            """
            SELECT
                a.action,a.detail,a.created_at,
                u.name operator
            FROM audit a
            LEFT JOIN users u ON u.id=a.user_id
            WHERE a.company_id=?
            ORDER BY a.id DESC
            LIMIT 500
            """,
            (u["company_id"],),
        )


@APP.get("/api/staff")
def staff(r: Request):
    with db() as c:
        u = user(c, r, ("owner",))

        return rows(
            c,
            """
            SELECT id,name,email,active,created_at
            FROM users
            WHERE company_id=? AND role='staff'
            ORDER BY name
            """,
            (u["company_id"],),
        )


@APP.post("/api/staff")
def addstaff(p: Staff, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))

        count = scalar(
            c.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM users
                WHERE company_id=? AND role='staff' AND active=1
                """,
                (u["company_id"],),
            ).fetchone()
        )

        if count >= 2:
            fail(
                "O plano inclui o patrão e dois funcionários.",
                409,
            )

        id = c.execute(
            """
            INSERT INTO users(company_id,name,email,password,role)
            VALUES(?,?,?,?,?)
            """,
            (
                u["company_id"],
                clean(p.name),
                emailcheck(p.email),
                hashpw(p.password),
                "staff",
            ),
        ).lastrowid

        audit(c, u, "funcionario.criado", id)

        return {"id": id}


def staffmember(c, u, id):
    x = tenant(c, "users", id, u)

    if x["role"] != "staff":
        fail("Funcionário não encontrado.", 404)

    return x


@APP.patch("/api/staff/{id}")
def staffactive(id: int, p: Active, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))
        x = staffmember(c, u, id)

        if p.active and not x["active"] and scalar(
            c.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM users
                WHERE company_id=? AND role='staff' AND active=1
                """,
                (u["company_id"],),
            ).fetchone()
        ) >= 2:
            fail("Limite de funcionários activos atingido.", 409)

        c.execute(
            "UPDATE users SET active=? WHERE id=?",
            (int(p.active), id),
        )

        c.execute(
            "DELETE FROM sessions WHERE user_id=?",
            (id,),
        )

        audit(c, u, "funcionario.estado", id)

        return {"ok": True}


@APP.post("/api/staff/{id}/reset")
def staffreset(id: int, p: Reset, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))
        staffmember(c, u, id)

        c.execute(
            "UPDATE users SET password=? WHERE id=?",
            (hashpw(p.password), id),
        )

        c.execute(
            "DELETE FROM sessions WHERE user_id=?",
            (id,),
        )

        audit(c, u, "funcionario.senha", id)

        return {"ok": True}


@APP.put("/api/company")
def companyname(p: CompanyName, r: Request):
    with db(True) as c:
        u = user(c, r, ("owner",))

        c.execute(
            "UPDATE companies SET name=? WHERE id=?",
            (
                clean(p.name),
                u["company_id"],
            ),
        )

        audit(c, u, "empresa.nome")

        return {"ok": True}


@APP.get("/api/subscription")
def subscription(r: Request):
    with db() as c:
        u = user(c, r, ("owner",), True)

        until = str(u["until_date"])[:10]
        grace = grace_until(until)

        return {
            "status": u["status"],
            "until_date": until,
            "grace_until": grace.isoformat(),
            "days_remaining": (
                date.fromisoformat(until) - nowdate()
            ).days,
            "grace_days_remaining": (
                grace - nowdate()
            ).days,
            "price": 100000,
            "payments": rows(
                c,
                """
                SELECT amount,reference,months,created_at
                FROM payments
                WHERE company_id=?
                ORDER BY id DESC
                """,
                (u["company_id"],),
            ),
        }


@APP.get("/api/admin/companies")
def companies(r: Request):
    with db() as c:
        user(c, r, ("superadmin",))

        return rows(
            c,
            """
            SELECT
                co.*,
                u.name AS owner,
                u.email AS email,
                (
                    SELECT COUNT(*)
                    FROM users
                    WHERE company_id=co.id AND active=1
                ) AS users,
                (
                    SELECT COALESCE(SUM(amount),0)
                    FROM payments
                    WHERE company_id=co.id
                ) AS paid
            FROM companies co
            LEFT JOIN users u
                ON u.id = (
                    SELECT id
                    FROM users
                    WHERE company_id=co.id AND role='owner'
                    ORDER BY id ASC
                    LIMIT 1
                )
            ORDER BY co.id DESC
            """,
        )


@APP.post("/api/admin/companies")
def admin_create(p: Signup, r: Request):
    with db(True) as c:
        u = user(c, r, ("superadmin",))

        id = c.execute(
            """
            INSERT INTO companies(name,until_date)
            VALUES(?,?)
            """,
            (
                clean(p.company),
                (nowdate() + timedelta(days=3)).isoformat(),
            ),
        ).lastrowid

        c.execute(
            """
            INSERT INTO users(company_id,name,email,password,role)
            VALUES(?,?,?,?,?)
            """,
            (
                id,
                clean(p.name),
                emailcheck(p.email),
                hashpw(p.password),
                "owner",
            ),
        )

        audit(
            c,
            u,
            "empresa.criada",
            id,
            id,
        )

        return {"id": id}


def getcompany(c, id):
    co = c.execute(
        "SELECT * FROM companies WHERE id=?",
        (id,),
    ).fetchone()

    if not co:
        fail("Empresa não encontrada.", 404)

    return co


@APP.patch("/api/admin/companies/{id}")
def status(id: int, p: Status, r: Request):
    if p.status not in ("trial", "active", "suspended"):
        fail("Estado inválido.")

    with db(True) as c:
        u = user(c, r, ("superadmin",))

        getcompany(c, id)

        c.execute(
            "UPDATE companies SET status=? WHERE id=?",
            (
                p.status,
                id,
            ),
        )

        audit(
            c,
            u,
            "subscricao.estado",
            p.status,
            id,
        )

        return {"ok": True}


@APP.post("/api/admin/companies/{id}/payment")
def payment(id: int, p: Payment, r: Request):
    with db(True) as c:
        u = user(c, r, ("superadmin",))
        co = getcompany(c, id)

        amount = scaled(p.amount, 100, True)

        if amount != 100000 * p.months:
            fail("O valor deve corresponder a 1.000 MT por mês.")

        a = max(
            date.fromisoformat(co["until_date"]),
            nowdate(),
        )

        m = a.month - 1 + p.months
        y = a.year + m // 12
        m = m % 12 + 1

        b = date(
            y,
            m,
            min(
                a.day,
                calendar.monthrange(y, m)[1],
            ),
        )

        c.execute(
            """
            INSERT INTO payments(company_id,amount,reference,months)
            VALUES(?,?,?,?)
            """,
            (
                id,
                amount,
                clean(p.reference),
                p.months,
            ),
        )

        c.execute(
            """
            UPDATE companies
            SET status='active',until_date=?
            WHERE id=?
            """,
            (
                b.isoformat(),
                id,
            ),
        )

        audit(
            c,
            u,
            "subscricao.pagamento",
            p.reference,
            id,
        )

        return {"until_date": b.isoformat()}


@APP.post("/api/admin/companies/{id}/reset")
def ownerreset(id: int, p: Reset, r: Request):
    with db(True) as c:
        u = user(c, r, ("superadmin",))
        getcompany(c, id)

        x = c.execute(
            """
            SELECT id
            FROM users
            WHERE company_id=? AND role='owner'
            """,
            (id,),
        ).fetchone()

        if not x:
            fail("Administrador da empresa não encontrado.", 404)

        c.execute(
            "UPDATE users SET password=? WHERE id=?",
            (
                hashpw(p.password),
                x["id"],
            ),
        )

        c.execute(
            "DELETE FROM sessions WHERE user_id=?",
            (x["id"],),
        )

        audit(c, u, "patrao.senha", id, id)

        return {"ok": True}


@APP.get("/api/admin/payments")
def allpayments(r: Request):
    with db() as c:
        user(c, r, ("superadmin",))

        return rows(
            c,
            """
            SELECT p.*,co.name company
            FROM payments p
            JOIN companies co ON co.id=p.company_id
            ORDER BY p.id DESC
            LIMIT 1000
            """,
        )


def daily_maintenance():
    today = nowdate()
    notifications = []

    try:
        with db(True) as c:
            companies = rows(
                c,
                """
                SELECT
                    co.id,co.name,co.status,co.until_date,
                    u.email,u.name owner
                FROM companies co
                JOIN users u
                    ON u.company_id=co.id
                    AND u.role='owner'
                WHERE co.status<>'suspended'
                """,
            )

            for co in companies:
                due = date.fromisoformat(
                    str(co["until_date"])[:10]
                )

                remaining = (due - today).days
                kind = None
                subject = ""
                body = ""

                if remaining in (7, 3, 1, 0):
                    kind = f"antes-{remaining}"

                    subject = (
                        "A sua subscrição Stokly está "
                        "prestes a terminar"
                    )

                    body = (
                        f"Olá {co['owner']},\n\n"
                        f"A subscrição de {co['name']} termina "
                        f"em {remaining} dia(s), na data "
                        f"{due.isoformat()}. Renove para evitar "
                        f"interrupções. Mensalidade: 1.000 MT."
                    )

                elif remaining in (-1, -GRACE_DAYS):
                    kind = (
                        f"periodo-tolerancia-{abs(remaining)}"
                    )

                    subject = (
                        "A sua subscrição Stokly está "
                        "no período de tolerância"
                    )

                    body = (
                        f"Olá {co['owner']},\n\n"
                        f"A subscrição de {co['name']} terminou "
                        f"em {due.isoformat()}. O período de "
                        f"tolerância termina em "
                        f"{grace_until(due).isoformat()}. "
                        f"Renove para manter o acesso."
                    )

                elif remaining < -GRACE_DAYS:
                    c.execute(
                        """
                        UPDATE companies
                        SET status='suspended'
                        WHERE id=?
                        """,
                        (co["id"],),
                    )

                    c.execute(
                        """
                        INSERT INTO audit(
                            company_id,user_id,action,detail
                        )
                        VALUES(
                            ?,NULL,'subscricao.suspensa',
                            'Período de tolerância terminado'
                        )
                        """,
                        (co["id"],),
                    )

                    kind = "suspensa"

                    subject = (
                        "A sua subscrição Stokly foi suspensa"
                    )

                    body = (
                        f"Olá {co['owner']},\n\n"
                        f"O período de tolerância da subscrição "
                        f"de {co['name']} terminou. Os dados "
                        f"permanecem guardados. Contacte o "
                        f"suporte Stokly após efectuar o "
                        f"pagamento para reactivar a conta."
                    )

                if kind and mail_configured():
                    exists = c.execute(
                        """
                        SELECT id
                        FROM subscription_notices
                        WHERE company_id=?
                        AND notice_date=?
                        AND kind=?
                        """,
                        (
                            co["id"],
                            today.isoformat(),
                            kind,
                        ),
                    ).fetchone()

                    if not exists:
                        notifications.append(
                            (
                                co["email"],
                                subject,
                                body,
                                co["id"],
                                kind,
                            )
                        )

        for email, subject, body, cid, kind in notifications:
            try:
                if send_mail(email, subject, body):
                    with db(True) as c:
                        c.execute(
                            """
                            INSERT INTO subscription_notices(
                                company_id,notice_date,kind
                            )
                            VALUES(?,?,?)
                            """,
                            (
                                cid,
                                today.isoformat(),
                                kind,
                            ),
                        )

            except Exception:
                LOG.exception(
                    "Falha ao enviar notificação de subscrição para %s",
                    email,
                )

    except Exception:
        LOG.exception(
            "Falha na manutenção diária de subscrições"
        )


def daily_backup():
    # Backups locais não são adequados para Vercel.
    # Em produção, utilizar os backups automáticos do fornecedor
    # PostgreSQL ou um serviço externo de backups.
    if IS_VERCEL:
        LOG.warning(
            "Backup local ignorado em Vercel. "
            "Utilize backups externos da base de dados."
        )
        return

    try:
        from backup import create_backup

        path = create_backup()

        LOG.info(
            "Backup diário concluído: %s",
            path,
        )

    except Exception:
        LOG.exception(
            "Falha no backup diário Stokly"
        )


# Endpoint para execução externa da manutenção.
# Pode ser chamado por um serviço de cron ou Vercel Cron.
@APP.post("/api/internal/maintenance")
def internal_maintenance(r: Request):
    secret = os.environ.get("STOKLY_CRON_SECRET", "")

    if not secret:
        fail("Manutenção externa não configurada.", 503)

    authorization = r.headers.get("authorization", "")
    expected = "Bearer " + secret

    if not hmac.compare_digest(authorization, expected):
        fail("Não autorizado.", 401)

    daily_maintenance()

    return {"ok": True}


HEADERS = [
    "codigo",
    "nome",
    "categoria",
    "unidade",
    "stock_minimo",
    "custo_unitario",
    "stock_inicial",
]


def safe_cell(v):
    if isinstance(v, str) and v.startswith(
        ("=", "+", "-", "@")
    ):
        return "'" + v

    return v


def sheet(wb, name, headers, data):
    ws = wb.create_sheet(name)
    ws.append(headers)

    for row in data:
        ws.append([
            safe_cell(v)
            for v in row
        ])

    for cell in ws[1]:
        cell.font = Font(
            bold=True,
            color="FFFFFF",
        )

        cell.fill = PatternFill(
            "solid",
            fgColor="176B58",
        )

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    for column in ws.columns:
        ws.column_dimensions[
            column[0].column_letter
        ].width = min(
            45,
            max(
                14,
                max(
                    len(str(x.value or ""))
                    for x in column
                ) + 2,
            ),
        )

    return ws


def excel(name, content):
    wb = Workbook()
    wb.remove(wb.active)

    for s, h, d in content:
        sheet(wb, s, h, d)

    f = io.BytesIO()
    wb.save(f)
    f.seek(0)

    return StreamingResponse(
        f,
        media_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": (
                f'attachment; filename="{name}.xlsx"'
            )
        },
    )


@APP.get("/api/excel/template")
def template(r: Request):
    with db() as c:
        user(c, r, ("owner",))

        return excel(
            "stokly-modelo",
            [
                (
                    "Artigos",
                    HEADERS,
                    [],
                )
            ],
        )


@APP.get("/api/excel/inventory")
def inventory_excel(r: Request):
    with db() as c:
        u = user(c, r, ("owner",))

        it = rows(
            c,
            """
            SELECT *
            FROM items
            WHERE company_id=?
            ORDER BY name
            """,
            (u["company_id"],),
        )

        return excel(
            "stokly-inventario",
            [
                (
                    "Inventario",
                    [
                        "codigo",
                        "nome",
                        "categoria",
                        "unidade",
                        "stock_actual",
                        "stock_minimo",
                        "custo_unitario",
                        "valor_stock",
                        "estado",
                    ],
                    [
                        (
                            x["sku"],
                            x["name"],
                            x["category"],
                            x["unit"],
                            x["qty"] / 1000,
                            x["min_qty"] / 1000,
                            x["cost"] / 100,
                            rounded(
                                x["qty"] * x["cost"],
                                1000,
                            ) / 100,
                            (
                                "Activo"
                                if x["active"]
                                else "Arquivado"
                            ),
                        )
                        for x in it
                    ],
                )
            ],
        )


@APP.get("/api/excel/report")
def report_excel(r: Request, start: str, end: str):
    with db() as c:
        u = user(c, r, ("owner",))
        d = report(c, u, start, end)

        return excel(
            "stokly-relatorio",
            [
                (
                    "Resumo",
                    ["Indicador", "Valor"],
                    [
                        (
                            k,
                            (
                                d[k]
                                if k == "sales_count"
                                else d[k] / 100
                            ),
                        )
                        for k in [
                            "sales_count",
                            "revenue",
                            "cogs",
                            "margin",
                            "waste",
                            "purchases",
                        ]
                    ],
                ),
                (
                    "Produtos",
                    [
                        "Produto",
                        "Quantidade",
                        "Receita",
                        "Custo",
                    ],
                    [
                        (
                            x["name"],
                            x["quantity"],
                            x["revenue"] / 100,
                            x["cost"] / 100,
                        )
                        for x in d["products"]
                    ],
                ),
                (
                    "Pagamentos",
                    ["Método", "Total"],
                    [
                        (
                            x["payment"],
                            x["total"] / 100,
                        )
                        for x in d["payments"]
                    ],
                ),
                (
                    "Consumo",
                    [
                        "Artigo",
                        "Unidade",
                        "Quantidade",
                    ],
                    [
                        (
                            x["name"],
                            x["unit"],
                            x["quantity"] / 1000,
                        )
                        for x in d["consumption"]
                    ],
                ),
            ],
        )


@APP.get("/api/excel/movements")
def move_excel(r: Request, start: str, end: str):
    with db() as c:
        u = user(c, r, ("owner",))

        a, b = history_period(start, end)

        data = rows(
            c,
            """
            SELECT
                m.*,
                i.name,
                i.unit,
                u.name operator
            FROM movements m
            JOIN items i ON i.id=m.item_id
            JOIN users u ON u.id=m.user_id
            WHERE m.company_id=?
            AND date(m.created_at,'+2 hours') BETWEEN ? AND ?
            ORDER BY m.id
            """,
            (
                u["company_id"],
                a,
                b,
            ),
        )

        return excel(
            "stokly-movimentos",
            [
                (
                    "Movimentos",
                    [
                        "Data",
                        "Artigo",
                        "Unidade",
                        "Tipo",
                        "Quantidade",
                        "Saldo",
                        "Custo unitário",
                        "Motivo",
                        "Operador",
                    ],
                    [
                        (
                            x["created_at"],
                            x["name"],
                            x["unit"],
                            x["kind"],
                            x["delta"] / 1000,
                            x["balance"] / 1000,
                            x["unit_cost"] / 100,
                            x["reason"],
                            x["operator"],
                        )
                        for x in data
                    ],
                )
            ],
        )


@APP.post("/api/excel/import")
def import_excel(
    r: Request,
    file: UploadFile = File(...),
    preview: bool = True,
):
    with db() as c:
        user(c, r, ("owner",))

    raw = file.file.read(5_000_001)

    if (
        len(raw) > 5_000_000
        or not (file.filename or "").lower().endswith(".xlsx")
    ):
        fail("Utilize um ficheiro XLSX até 5 MB.")

    wb = None

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if sum(
                i.file_size
                for i in z.infolist()
            ) > 40_000_000:
                fail("Ficheiro demasiado grande.")

        wb = load_workbook(
            io.BytesIO(raw),
            read_only=True,
            data_only=False,
        )

        ws = wb.active
        data = ws.iter_rows(values_only=True)
        header = next(data, ())

        if list(header[:7]) != HEADERS:
            fail(
                "Cabeçalho inválido. Utilize o modelo Stokly."
            )

        parsed = []
        seen = set()
        row_results = []

        with db() as c:
            u = user(c, r, ("owner",))

            existing = {
                x["sku"]: x
                for x in rows(
                    c,
                    """
                    SELECT *
                    FROM items
                    WHERE company_id=?
                    """,
                    (u["company_id"],),
                )
            }

        for line, row in enumerate(data, 2):
            if line > 5001:
                fail(
                    "Máximo de 5.000 linhas por importação."
                )

            if not row or not any(
                v is not None
                for v in row
            ):
                continue

            sku = ""
            name = ""

            try:
                if (
                    len(row) < 7
                    or any(
                        isinstance(v, str) and v.startswith("=")
                        for v in row[:7]
                    )
                ):
                    fail(
                        "Linha incompleta ou contém fórmulas."
                    )

                p = Item(
                    sku=str(row[0] or ""),
                    name=str(row[1] or ""),
                    category=str(row[2] or ""),
                    unit=str(row[3] or "un"),
                    minimum=row[4] or 0,
                    cost=row[5] or 0,
                    opening=row[6] or 0,
                )

                sku = clean(p.sku, 60).upper()
                name = clean(p.name)

                scaled(p.minimum)
                scaled(p.cost, 100)
                scaled(p.opening)

                if p.unit not in UNITS:
                    fail("Unidade inválida.")

                if sku in seen:
                    fail(
                        "Código duplicado dentro do ficheiro."
                    )

                seen.add(sku)

                old = existing.get(sku)

                if old:
                    if p.opening or p.unit != old["unit"]:
                        fail(
                            "Artigo existente: stock inicial "
                            "deve ser zero e unidade não pode mudar."
                        )

                    status = "actualizar"
                    parsed.append(
                        (line, p, "update")
                    )

                else:
                    status = "novo"
                    parsed.append(
                        (line, p, "new")
                    )

                row_results.append(
                    {
                        "line": line,
                        "sku": sku,
                        "name": name,
                        "status": status,
                        "message": "Pronto para importar.",
                    }
                )

            except Exception as e:
                detail = (
                    getattr(e, "detail", None)
                    or str(e)
                    or "Dados inválidos."
                )

                duplicate = (
                    "duplicado"
                    in detail.lower()
                )

                row_results.append(
                    {
                        "line": line,
                        "sku": sku,
                        "name": name,
                        "status": (
                            "duplicado"
                            if duplicate
                            else "inválido"
                        ),
                        "message": detail,
                    }
                )

    except HTTPException:
        raise

    except Exception:
        fail(
            "Não foi possível ler o ficheiro Excel."
        )

    finally:
        if wb is not None:
            wb.close()

    created = sum(
        1
        for _, _, k in parsed
        if k == "new"
    )

    updated = sum(
        1
        for _, _, k in parsed
        if k == "update"
    )

    invalid = sum(
        1
        for x in row_results
        if x["status"] == "inválido"
    )

    duplicates = sum(
        1
        for x in row_results
        if x["status"] == "duplicado"
    )

    if preview:
        return {
            "created": created,
            "updated": updated,
            "invalid": invalid,
            "duplicates": duplicates,
            "preview": True,
            "rows": row_results,
        }

    if invalid or duplicates:
        fail(
            "Corrija as linhas inválidas ou duplicadas "
            "antes de importar."
        )

    if not parsed:
        fail(
            "Não existem artigos válidos no ficheiro."
        )

    with db(True) as c:
        u = user(c, r, ("owner",))

        existing = {
            x["sku"]: x
            for x in rows(
                c,
                """
                SELECT *
                FROM items
                WHERE company_id=?
                """,
                (u["company_id"],),
            )
        }

        for line, p, kind in parsed:
            old = existing.get(
                p.sku.strip().upper()
            )

            if kind == "update":
                if (
                    not old
                    or p.opening
                    or p.unit != old["unit"]
                ):
                    fail(
                        f"Linha {line}: os dados mudaram "
                        "desde a validação. Valide novamente.",
                        409,
                    )

                c.execute(
                    """
                    UPDATE items
                    SET name=?,category=?,min_qty=?,cost=?
                    WHERE id=?
                    """,
                    (
                        clean(p.name),
                        p.category[:120],
                        scaled(p.minimum),
                        scaled(p.cost, 100),
                        old["id"],
                    ),
                )

            else:
                if old:
                    fail(
                        f"Linha {line}: o código já existe. "
                        "Valide novamente.",
                        409,
                    )

                newitem(c, u, p)

        audit(
            c,
            u,
            "excel.importado",
            f"{created} novos; {updated} actualizados",
        )

    return {
        "created": created,
        "updated": updated,
        "invalid": 0,
        "duplicates": 0,
        "preview": False,
        "rows": row_results,
    }


APP.mount(
    "/static",
    StaticFiles(directory=ROOT / "static"),
    name="static",
)


@APP.get("/health")
def health():
    with db() as c:
        c.execute("SELECT 1")

        return {
            "status": "ok",
            "database": (
                "postgresql"
                if is_postgres()
                else "sqlite"
            ),
        }


@APP.get("/")
def index():
    return FileResponse(
        ROOT / "static" / "index.html"
    )


@APP.get("/manifest.webmanifest")
def manifest():
    return FileResponse(
        ROOT / "static" / "manifest.webmanifest",
        media_type="application/manifest+json",
    )


@APP.get("/sw.js")
def sw():
    return FileResponse(
        ROOT / "static" / "sw.js",
        media_type="application/javascript",
    )