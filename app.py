import hashlib
import os
import re
import secrets
import smtplib
import ssl
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import psycopg as psycopg_module
    from psycopg.rows import dict_row
except ImportError:
    psycopg_module = None
    dict_row = None

if psycopg_module is None:
    DATABASE_ERROR_TYPES = (sqlite3.Error,)
    DATABASE_INTEGRITY_ERROR_TYPES = (sqlite3.IntegrityError,)
else:
    DATABASE_ERROR_TYPES = (sqlite3.Error, psycopg_module.Error)
    DATABASE_INTEGRITY_ERROR_TYPES = (
        sqlite3.IntegrityError,
        psycopg_module.IntegrityError,
    )


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
ON_VERCEL = os.environ.get("VERCEL") == "1"
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_POSTGRES = bool(DATABASE_URL)
DEFAULT_DATABASE = Path("/tmp/club.db") if ON_VERCEL else BASE_DIR / "club.db"
DATABASE = Path(os.environ.get("CLUB_DATABASE") or DEFAULT_DATABASE)
if ON_VERCEL and not USE_POSTGRES:
    configured_database = DATABASE.resolve()
    project_root = BASE_DIR.resolve()
    if configured_database == project_root or project_root in configured_database.parents:
        DATABASE = Path(tempfile.gettempdir()) / "club.db"
_DATABASE_INITIALIZATION_LOCK = threading.Lock()
_initialized_database = None
FOUNDER_EMAIL = (
    os.environ.get("FOUNDER_EMAIL", "skyred.aj@gmail.com").strip().casefold()
    or "skyred.aj@gmail.com"
)
FOUNDER_SETUP_TOKEN = os.environ.get("FOUNDER_SETUP_TOKEN", "").strip()
SMTP_SENDER_EMAIL = (
    os.environ.get("SMTP_SENDER_EMAIL", FOUNDER_EMAIL).strip() or FOUNDER_EMAIL
)
PASSWORD_MIN_LENGTH = 12
APPLICATION_RATE_LIMIT = 3
PASSWORD_RESET_TTL = timedelta(minutes=15)
PASSWORD_RESET_RESEND_DELAY = timedelta(minutes=1)
EVENT_CATEGORIES = ("CRUISE", "CAR MEET", "DRIVE", "MONTAGE")
MARKETPLACE_COUNTRIES = (
    ("Australia", "AUD"),
    ("Brazil", "BRL"),
    ("Canada", "CAD"),
    ("China", "CNY"),
    ("France", "EUR"),
    ("Germany", "EUR"),
    ("Hong Kong", "HKD"),
    ("India", "INR"),
    ("Indonesia", "IDR"),
    ("Japan", "JPY"),
    ("Malaysia", "MYR"),
    ("Mexico", "MXN"),
    ("New Zealand", "NZD"),
    ("Philippines", "PHP"),
    ("Singapore", "SGD"),
    ("South Africa", "ZAR"),
    ("South Korea", "KRW"),
    ("Switzerland", "CHF"),
    ("Thailand", "THB"),
    ("United Arab Emirates", "AED"),
    ("United Kingdom", "GBP"),
    ("United States", "USD"),
    ("Vietnam", "VND"),
    ("Other", ""),
)
MARKETPLACE_CURRENCIES = (
    "AED",
    "AUD",
    "BRL",
    "CAD",
    "CHF",
    "CNY",
    "EUR",
    "GBP",
    "HKD",
    "IDR",
    "INR",
    "JPY",
    "KRW",
    "MYR",
    "MXN",
    "NZD",
    "PHP",
    "SGD",
    "THB",
    "USD",
    "VND",
    "ZAR",
)
PREFERRED_ACTIVITIES = (
    "Cruises",
    "Car meets and showcases",
    "Mountain and touge runs",
    "All of these",
)
FOUNDERS = (
    {"gamer_tag": "Skyred", "role": "FOUNDER"},
    {"gamer_tag": "Saiyxn", "role": "CO-FOUNDER"},
)

app = Flask(
    __name__,
    static_folder=str(BASE_DIR / "static"),
    template_folder=str(BASE_DIR / "templates"),
)
app.url_map.strict_slashes = False
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
secret_key = os.environ.get("SECRET_KEY", "").strip()
if ON_VERCEL and not secret_key:
    app.logger.warning(
        "SECRET_KEY is missing; using an ephemeral key. Configure SECRET_KEY in "
        "Vercel Environment Variables to keep sessions valid across cold starts."
    )
app.config["SECRET_KEY"] = secret_key or os.urandom(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = ON_VERCEL

EVENTS = [
    {
        "id": "night-cruise",
        "date": "FRI · 20:30",
        "title": "Midnight Mountain Run",
        "location": "Akina Pass · Lobby 04",
        "description": "A relaxed convoy up the pass. Bring a street build and a full tank.",
        "tag": "CRUISE",
        "icon": "↗",
    },
    {
        "id": "meet-and-show",
        "date": "SAT · 19:00",
        "title": "Meet, Park & Show",
        "location": "City Center · Lobby 12",
        "description": "Park up, show off your latest build, and vote for the crowd favorite.",
        "tag": "CAR MEET",
        "icon": "✳",
    },
    {
        "id": "touge-session",
        "date": "SUN · 21:00",
        "title": "Touge Practice Night",
        "location": "West Mountain · Lobby 02",
        "description": "Friendly practice runs with clean driving and good vibes only.",
        "tag": "DRIVE",
        "icon": "⌁",
    },
]


class PostgresConnection:
    def __init__(self, connection):
        self._connection = connection

    @staticmethod
    def _adapt_query(query):
        if query.strip().upper() == "BEGIN IMMEDIATE":
            return "SELECT pg_advisory_xact_lock(719284610377)"
        return query.replace("?", "%s")

    def execute(self, query, parameters=()):
        return self._connection.execute(self._adapt_query(query), parameters)

    def executemany(self, query, parameters):
        return self._connection.executemany(self._adapt_query(query), parameters)


@contextmanager
def _get_db_connection():
    if USE_POSTGRES:
        if psycopg_module is None:
            raise RuntimeError("Install psycopg[binary] to use DATABASE_URL.")
        connection = psycopg_module.connect(
            DATABASE_URL,
            row_factory=dict_row,
            connect_timeout=5,
        )
        try:
            with connection:
                yield PostgresConnection(connection)
        finally:
            connection.close()
        return

    connection = sqlite3.connect(DATABASE, timeout=15)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _database_identity():
    if USE_POSTGRES:
        return ("postgres", DATABASE_URL)
    return ("sqlite", str(DATABASE))


def ensure_database_initialized():
    global _initialized_database
    database_identity = _database_identity()
    if _initialized_database == database_identity:
        return

    with _DATABASE_INITIALIZATION_LOCK:
        if _initialized_database != database_identity:
            initialize_database()


@contextmanager
def get_db():
    ensure_database_initialized()
    with _get_db_connection() as connection:
        yield connection


def table_exists(connection, table_name):
    if USE_POSTGRES:
        row = connection.execute(
            """
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = current_schema() AND table_name = ?
            """,
            (table_name,),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
    return row is not None


def table_columns(connection, table_name):
    if USE_POSTGRES:
        rows = connection.execute(
            """
            SELECT column_name AS name FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = ?
            """,
            (table_name,),
        ).fetchall()
    else:
        rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row["name"] for row in rows}


def initialize_database():
    global _initialized_database
    if not USE_POSTGRES:
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
    id_column = "BIGSERIAL PRIMARY KEY" if USE_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
    timestamp_default = (
        "CURRENT_TIMESTAMP::text" if USE_POSTGRES else "CURRENT_TIMESTAMP"
    )
    email_column = (
        "TEXT NOT NULL UNIQUE"
        if USE_POSTGRES
        else "TEXT NOT NULL COLLATE NOCASE UNIQUE"
    )
    gamer_tag_column = (
        "TEXT NOT NULL UNIQUE"
        if USE_POSTGRES
        else "TEXT NOT NULL COLLATE NOCASE UNIQUE"
    )
    gamer_tag_value_column = (
        "TEXT NOT NULL"
        if USE_POSTGRES
        else "TEXT NOT NULL COLLATE NOCASE"
    )
    with _get_db_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS users (
                id {id_column},
                user_email {email_column},
                gamer_tag {gamer_tag_column},
                go_to_ride TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                verification_token_hash TEXT UNIQUE,
                verification_expires_at TEXT,
                verification_sent_at TEXT,
                password_reset_token_hash TEXT UNIQUE,
                password_reset_expires_at TEXT,
                password_reset_sent_at TEXT,
                verified_at TEXT,
                session_version INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT {timestamp_default}
            )
            """
        )
        account_columns = table_columns(connection, "users")
        for column in (
            "verification_token_hash",
            "verification_expires_at",
            "verification_sent_at",
            "password_reset_token_hash",
            "password_reset_expires_at",
            "password_reset_sent_at",
            "verified_at",
        ):
            if column not in account_columns:
                connection.execute(f"ALTER TABLE users ADD COLUMN {column} TEXT")
        if "session_version" not in account_columns:
            connection.execute(
                "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"
            )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        if table_exists(connection, "member_accounts"):
            migration = connection.execute(
                "SELECT 1 FROM app_metadata WHERE key = ?",
                ("legacy_member_accounts_migrated_v1",),
            ).fetchone()
            if migration is None:
                legacy_account_columns = table_columns(connection, "member_accounts")
                for column in (
                    "verification_token_hash",
                    "verification_expires_at",
                    "verification_sent_at",
                    "password_reset_token_hash",
                    "password_reset_expires_at",
                    "password_reset_sent_at",
                    "verified_at",
                ):
                    if column not in legacy_account_columns:
                        connection.execute(
                            f"ALTER TABLE member_accounts ADD COLUMN {column} TEXT"
                        )
                if "session_version" not in legacy_account_columns:
                    connection.execute(
                        "ALTER TABLE member_accounts "
                        "ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"
                    )
                connection.execute(
                    """
                    INSERT INTO users (
                        id, user_email, gamer_tag, go_to_ride, password_hash,
                        verification_token_hash, verification_expires_at,
                        verification_sent_at, password_reset_token_hash,
                        password_reset_expires_at, password_reset_sent_at,
                        verified_at, session_version, created_at
                    )
                    SELECT id, email, gamer_tag, favorite_car, password_hash,
                           verification_token_hash, verification_expires_at,
                           verification_sent_at, password_reset_token_hash,
                           password_reset_expires_at, password_reset_sent_at,
                           verified_at, session_version, created_at
                    FROM member_accounts
                    WHERE TRUE
                    ON CONFLICT DO NOTHING
                    """
                )
                connection.execute(
                    "INSERT INTO app_metadata (key, value) VALUES (?, ?) ON CONFLICT DO NOTHING",
                    ("legacy_member_accounts_migrated_v1", "1"),
                )
        verification_migration_key = (
            f"founder_email_verification_v1:{FOUNDER_EMAIL}"
        )
        verification_migration = connection.execute(
            "SELECT 1 FROM app_metadata WHERE key = ?",
            (verification_migration_key,),
        ).fetchone()
        if verification_migration is None:
            connection.execute(
                """
                UPDATE users
                SET verification_token_hash = NULL,
                    verification_expires_at = NULL,
                    verification_sent_at = NULL,
                    verified_at = NULL
                WHERE LOWER(user_email) = LOWER(?)
                """,
                (FOUNDER_EMAIL,),
            )
            connection.execute(
                "INSERT INTO app_metadata (key, value) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (verification_migration_key, "1"),
            )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS applications (
                id {id_column},
                account_id INTEGER NOT NULL,
                applicant_name TEXT NOT NULL,
                car_build TEXT NOT NULL,
                applicant_email TEXT NOT NULL,
                favorite_activity TEXT NOT NULL,
                play_schedule TEXT NOT NULL,
                notes TEXT NOT NULL,
                created_at TEXT NOT NULL,
                email_sent_at TEXT,
                age INTEGER,
                in_game_name TEXT,
                gc_nickname TEXT,
                active_player_agreed INTEGER,
                respectful_conduct_agreed INTEGER,
                teamwork_agreed INTEGER,
                group_chat_agreed INTEGER,
                main_account_confirmed INTEGER,
                facebook_profile_url TEXT,
                contact_number TEXT,
                id_type TEXT,
                id_agreed INTEGER,
                final_reminder_agreed INTEGER,
                agreement_timestamp TEXT,
                account_gamer_tag TEXT,
                go_to_ride TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
            )
            """
        )
        application_columns = table_columns(connection, "applications")
        application_migrations = {
            "age": "INTEGER",
            "in_game_name": "TEXT",
            "gc_nickname": "TEXT",
            "active_player_agreed": "INTEGER",
            "respectful_conduct_agreed": "INTEGER",
            "teamwork_agreed": "INTEGER",
            "group_chat_agreed": "INTEGER",
            "main_account_confirmed": "INTEGER",
            "facebook_profile_url": "TEXT",
            "contact_number": "TEXT",
            "id_type": "TEXT",
            "id_agreed": "INTEGER",
            "final_reminder_agreed": "INTEGER",
            "agreement_timestamp": "TEXT",
            "account_gamer_tag": "TEXT",
            "go_to_ride": "TEXT",
            "status": "TEXT NOT NULL DEFAULT 'pending'",
        }
        migrate_existing_applications = "status" not in application_columns
        for column, column_type in application_migrations.items():
            if column not in application_columns:
                connection.execute(
                    f"ALTER TABLE applications ADD COLUMN {column} {column_type}"
                )
        if migrate_existing_applications:
            connection.execute(
                """
                UPDATE applications SET status = 'approved'
                WHERE email_sent_at IS NOT NULL
                """
            )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_applications_account_created_at
            ON applications(account_id, created_at)
            """
        )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS members (
                id {id_column},
                gamer_tag {gamer_tag_column},
                favorite_car TEXT NOT NULL,
                account_id INTEGER UNIQUE,
                created_at TEXT NOT NULL DEFAULT {timestamp_default}
            )
            """
        )
        member_columns = table_columns(connection, "members")
        if "account_id" not in member_columns:
            connection.execute("ALTER TABLE members ADD COLUMN account_id INTEGER")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_members_account_id
            ON members(account_id)
            WHERE account_id IS NOT NULL
            """
        )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS rsvps (
                id {id_column},
                event_id TEXT NOT NULL,
                gamer_tag {gamer_tag_value_column},
                account_id INTEGER,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT {timestamp_default},
                UNIQUE(event_id, gamer_tag)
            )
            """
        )
        rsvp_columns = table_columns(connection, "rsvps")
        if "account_id" not in rsvp_columns:
            connection.execute("ALTER TABLE rsvps ADD COLUMN account_id INTEGER")
        if "status" not in rsvp_columns:
            connection.execute(
                "ALTER TABLE rsvps ADD COLUMN status TEXT NOT NULL DEFAULT 'approved'"
            )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS marketplace_listings (
                id {id_column},
                account_id INTEGER NOT NULL,
                gamer_tag {gamer_tag_value_column},
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                country TEXT NOT NULL,
                currency TEXT NOT NULL,
                price_amount TEXT NOT NULL,
                contact_email TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT {timestamp_default}
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_marketplace_listings_created_at
            ON marketplace_listings(created_at, id)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                date TEXT NOT NULL,
                title TEXT NOT NULL,
                location TEXT NOT NULL,
                description TEXT NOT NULL,
                tag TEXT NOT NULL,
                sort_order INTEGER NOT NULL,
                icon TEXT NOT NULL DEFAULT '↗'
            )
            """
        )
        if table_exists(connection, "club_events"):
            migration = connection.execute(
                "SELECT 1 FROM app_metadata WHERE key = ?",
                ("legacy_events_migrated_v1",),
            ).fetchone()
            if migration is None:
                legacy_event_columns = table_columns(connection, "club_events")
                if "icon" not in legacy_event_columns:
                    connection.execute(
                        "ALTER TABLE club_events ADD COLUMN icon TEXT NOT NULL DEFAULT '↗'"
                    )
                    connection.execute(
                        "UPDATE club_events SET icon = '✳' WHERE id = 'meet-and-show'"
                    )
                    connection.execute(
                        "UPDATE club_events SET icon = '⌁' WHERE id = 'touge-session'"
                    )
                legacy_events = connection.execute(
                    """
                    SELECT id, date, title, location, description, tag,
                           sort_order, icon
                    FROM club_events
                    ORDER BY sort_order, id
                    """
                ).fetchall()
                connection.executemany(
                    """
                    INSERT INTO events
                        (id, date, title, location, description, tag, sort_order, icon)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    [
                        (
                            event["id"],
                            event["date"],
                            event["title"],
                            event["location"],
                            event["description"],
                            event["tag"],
                            event["sort_order"],
                            event["icon"],
                        )
                        for event in legacy_events
                    ],
                )
                connection.execute(
                    "INSERT INTO app_metadata (key, value) VALUES (?, ?) ON CONFLICT DO NOTHING",
                    ("legacy_events_migrated_v1", "1"),
                )
        if table_exists(connection, "event_rsvps"):
            migration = connection.execute(
                "SELECT 1 FROM app_metadata WHERE key = ?",
                ("legacy_rsvps_migrated_v1",),
            ).fetchone()
            if migration is None:
                legacy_rsvps = connection.execute(
                    "SELECT event_id, gamer_tag, created_at FROM event_rsvps"
                ).fetchall()
                connection.executemany(
                    """
                    INSERT INTO rsvps (event_id, gamer_tag, created_at, status)
                    VALUES (?, ?, ?, 'approved')
                    ON CONFLICT DO NOTHING
                    """,
                    [
                        (row["event_id"], row["gamer_tag"], row["created_at"])
                        for row in legacy_rsvps
                    ],
                )
                connection.execute(
                    "INSERT INTO app_metadata (key, value) VALUES (?, ?) ON CONFLICT DO NOTHING",
                    ("legacy_rsvps_migrated_v1", "1"),
                )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users (LOWER(user_email))"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_gamer_tag_lower ON users (LOWER(gamer_tag))"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_members_gamer_tag_lower ON members (LOWER(gamer_tag))"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_rsvps_event_gamer_lower ON rsvps (event_id, LOWER(gamer_tag))"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_rsvps_event_id ON rsvps(event_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_rsvps_status ON rsvps(status)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status)"
        )
        event_count = connection.execute(
            "SELECT COUNT(*) AS count FROM events"
        ).fetchone()["count"]
        if event_count == 0:
            connection.executemany(
                """
                INSERT INTO events
                    (id, date, title, location, description, tag, sort_order, icon)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO NOTHING
                """,
                [
                    (
                        event["id"],
                        event["date"],
                        event["title"],
                        event["location"],
                        event["description"],
                        event["tag"],
                        order,
                        event["icon"],
                    )
                    for order, event in enumerate(EVENTS)
                ],
            )
    _initialized_database = _database_identity()


def get_events():
    with get_db() as connection:
        rows = connection.execute(
            """
            SELECT id, date, title, location, description, tag, icon, sort_order
            FROM events
            ORDER BY sort_order, id
            """
        ).fetchall()
    return [dict(row) for row in rows]


def clear_member_session():
    for key in (
        "member_account_id",
        "member_email",
        "user_email",
        "gamer_tag",
        "go_to_ride",
        "is_founder",
        "session_version",
        "csrf_token",
    ):
        session.pop(key, None)


def is_founder_email(email):
    return isinstance(email, str) and email.casefold() == FOUNDER_EMAIL


def set_member_session(account):
    session.clear()
    sync_member_session(account)
    session["csrf_token"] = secrets.token_urlsafe(32)


def sync_member_session(account):
    session["member_account_id"] = account["id"]
    session["user_email"] = account["email"]
    session["member_email"] = account["email"]
    session["gamer_tag"] = account["gamer_tag"]
    session["go_to_ride"] = account["favorite_car"]
    session["is_founder"] = is_founder_email(account["email"])
    session["session_version"] = account["session_version"]


def member_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        account_id = session.get("member_account_id")
        if account_id is None:
            flash("Sign in with a player account to continue.", "error")
            return redirect(url_for("account_login_page"))

        with get_db() as connection:
            account = connection.execute(
                """
                SELECT id, user_email AS email, gamer_tag,
                       go_to_ride AS favorite_car, session_version
                FROM users
                WHERE id = ?
                """,
                (account_id,),
            ).fetchone()
        if (
            account is None
            or session.get("session_version", 0) != account["session_version"]
        ):
            clear_member_session()
            flash("Please sign in with a player account to continue.", "error")
            return redirect(url_for("account_login_page"))

        sync_member_session(account)
        g.member_account = account
        return view(*args, **kwargs)

    return wrapped


def founder_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        account_id = session.get("member_account_id")
        if account_id is None:
            return jsonify(error="Founder access required."), 403

        with get_db() as connection:
            account = connection.execute(
                """
                SELECT id, user_email AS email, gamer_tag,
                       go_to_ride AS favorite_car, session_version
                FROM users
                WHERE id = ?
                """,
                (account_id,),
            ).fetchone()
        if (
            account is None
            or session.get("session_version", 0) != account["session_version"]
        ):
            clear_member_session()
            return jsonify(error="Founder access required."), 403
        if not is_founder_email(account["email"]):
            return jsonify(error="Founder access required."), 403

        sync_member_session(account)
        g.member_account = account
        return view(*args, **kwargs)

    return wrapped


def api_member_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        account_id = session.get("member_account_id")
        if account_id is None:
            return jsonify(error="Please sign in before submitting an application."), 401

        with get_db() as connection:
            account = connection.execute(
                """
                SELECT id, user_email AS email, gamer_tag,
                       go_to_ride AS favorite_car, session_version
                FROM users
                WHERE id = ?
                """,
                (account_id,),
            ).fetchone()
        if (
            account is None
            or session.get("session_version", 0) != account["session_version"]
        ):
            clear_member_session()
            return jsonify(error="Your session expired. Please sign in again."), 401

        sync_member_session(account)
        g.member_account = account
        return view(*args, **kwargs)

    return wrapped





def csrf_token():
    token = session.get("csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def valid_csrf_token():
    token = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    return bool(token and expected) and secrets.compare_digest(token, expected)


def valid_api_csrf_token():
    token = request.headers.get("X-CSRF-Token", "")
    expected = session.get("csrf_token", "")
    return bool(token and expected) and secrets.compare_digest(token, expected)


def normalize_event_payload(payload):
    if not isinstance(payload, dict):
        return None, "A JSON event object is required."

    category = payload.get("category")
    icon = payload.get("icon")
    day = payload.get("day")
    event_time = payload.get("time")
    title = payload.get("title")
    location = payload.get("location")
    description = payload.get("description")

    if not all(
        isinstance(value, str)
        for value in (category, icon, day, event_time, title, location, description)
    ):
        return None, "Complete every event field."

    category = category.strip().upper()
    day = day.strip().upper()
    icon = icon.strip()
    event_time = event_time.strip()
    title = title.strip()
    location = location.strip()
    description = description.strip()

    if category not in EVENT_CATEGORIES:
        return None, "Choose a supported event category."
    if day not in ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"):
        return None, "Choose a valid day."
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", event_time):
        return None, "Enter a valid time in 24-hour HH:MM format."
    if not icon or len(icon) > 16:
        return None, "Enter an icon no longer than 16 characters."
    if not title or len(title) > 100:
        return None, "Enter a title of 1 to 100 characters."
    if not location or len(location) > 120:
        return None, "Enter a location of 1 to 120 characters."
    if not description or len(description) > 500:
        return None, "Enter a description of 1 to 500 characters."

    return {
        "tag": category,
        "icon": icon,
        "date": f"{day} · {event_time}",
        "title": title,
        "location": location,
        "description": description,
    }, None


def api_event(event, going=0):
    day, separator, event_time = event["date"].partition(" · ")
    return {
        "id": event["id"],
        "category": event["tag"],
        "icon": event["icon"],
        "day": day if separator else "",
        "time": event_time if separator else "",
        "date": event["date"],
        "title": event["title"],
        "location": event["location"],
        "description": event["description"],
        "going": going,
    }


def valid_email(email):
    return bool(
        len(email) <= 254
        and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
    )


def issue_password_reset(connection, account_id):
    reset_code = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    connection.execute(
        """
        UPDATE users
        SET password_reset_token_hash = ?,
            password_reset_expires_at = ?,
            password_reset_sent_at = ?
        WHERE id = ?
        """,
        (
            hashlib.sha256(reset_code.encode("utf-8")).hexdigest(),
            (now + PASSWORD_RESET_TTL).strftime("%Y-%m-%d %H:%M:%S"),
            now.strftime("%Y-%m-%d %H:%M:%S"),
            account_id,
        ),
    )
    return reset_code


def normalize_application_payload(payload, account):
    if not isinstance(payload, dict):
        return None, "Submit the application as JSON."

    text_fields = (
        "applicant_name",
        "in_game_name",
        "gc_nickname",
        "favorite_activity",
        "play_schedule",
        "facebook_profile_url",
        "contact_number",
        "id_type",
    )
    values = {}
    for field in text_fields:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            return None, "Please complete every required application field."
        values[field] = value.strip()

    notes = payload.get("notes", "")
    if notes is None:
        notes = ""
    if not isinstance(notes, str):
        return None, "Notes must be text."
    values["notes"] = notes.strip()

    age_value = payload.get("age")
    if isinstance(age_value, bool):
        return None, "Enter your age as a whole number."
    if isinstance(age_value, int):
        age = age_value
    elif isinstance(age_value, str) and re.fullmatch(r"\d{1,3}", age_value.strip()):
        age = int(age_value.strip())
    else:
        return None, "Enter your age as a whole number."
    if age < 16:
        return None, "Applicants must be at least 16 years old."

    checkbox_fields = (
        "active_player_agreed",
        "respectful_conduct_agreed",
        "teamwork_agreed",
        "group_chat_agreed",
        "main_account_confirmed",
        "id_agreed",
        "final_reminder_agreed",
    )
    if any(
        payload.get(field) is not True and payload.get(field) != "true"
        for field in checkbox_fields
    ):
        return None, "Please confirm every required agreement before submitting."

    if not valid_email(account["email"]):
        return None, "Your signed-in email is invalid. Sign in again to continue."
    if len(values["applicant_name"]) > 100:
        return None, "Full name must be 100 characters or fewer."
    if (
        len(values["in_game_name"]) > 64
        or not values["in_game_name"].startswith("MSS • ")
        or not values["in_game_name"][6:].strip()
    ):
        return None, "In-game name must use the format MSS • Your Name."
    if len(values["gc_nickname"]) > 80:
        return None, "GC nickname must be 80 characters or fewer."
    if values["favorite_activity"] not in PREFERRED_ACTIVITIES:
        return None, "Choose one of the listed favorite activities."
    if len(values["play_schedule"]) > 60:
        return None, "Play schedule must be 60 characters or fewer."
    if len(values["facebook_profile_url"]) > 2048:
        return None, "Facebook profile link must be 2048 characters or fewer."
    if len(values["contact_number"]) > 32:
        return None, "Contact number must be 32 characters or fewer."
    if values["id_type"] not in ("School ID", "Government ID", "Other Valid ID"):
        return None, "Choose a valid ID type."
    if len(values["notes"]) > 500:
        return None, "Notes must be 500 characters or fewer."

    single_line_fields = (
        "applicant_name",
        "in_game_name",
        "gc_nickname",
        "play_schedule",
        "facebook_profile_url",
        "contact_number",
    )
    if any(
        ord(character) < 32 or ord(character) == 127
        for field in single_line_fields
        for character in values[field]
    ):
        return None, "Remove line breaks and control characters from the fields."

    try:
        facebook_url = urlsplit(values["facebook_profile_url"])
        facebook_host = (facebook_url.hostname or "").casefold()
        facebook_port = facebook_url.port
    except ValueError:
        return None, "Enter a valid Facebook profile link."
    if (
        facebook_url.scheme.casefold() != "https"
        or facebook_host not in {"facebook.com", "www.facebook.com", "m.facebook.com"}
        or facebook_port not in (None, 443)
        or (facebook_url.path in ("", "/") and not facebook_url.query)
        or facebook_url.username
        or facebook_url.password
    ):
        return None, "Enter a valid HTTPS Facebook profile link."

    contact_number = values["contact_number"]
    contact_digits = re.sub(r"\D", "", contact_number)
    if (
        not re.fullmatch(r"[+0-9().\-\s]+", contact_number)
        or not 7 <= len(contact_digits) <= 15
        or contact_number.count("+") > 1
        or ("+" in contact_number and not contact_number.startswith("+"))
    ):
        return None, "Enter a valid contact number, including its country code if needed."

    values["age"] = age
    values["applicant_email"] = account["email"]
    values["gamer_tag"] = account["gamer_tag"]
    values["go_to_ride"] = account["favorite_car"]
    for field in checkbox_fields:
        values[field] = True
    return values, None


def gmail_app_password():
    password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "")
    if not password:
        raise RuntimeError("GMAIL_APP_PASSWORD is not configured.")
    return password


def send_gmail_message(message: EmailMessage) -> None:
    if not valid_email(FOUNDER_EMAIL) or not valid_email(SMTP_SENDER_EMAIL):
        raise RuntimeError("Founder or SMTP sender email is not configured correctly.")
    password = gmail_app_password()
    with smtplib.SMTP_SSL(
        "smtp.gmail.com",
        465,
        timeout=15,
        context=ssl.create_default_context(),
    ) as smtp:
        smtp.login(SMTP_SENDER_EMAIL, password)
        smtp.send_message(message)


def send_signup_email(
    signup_email: str,
    gamer_tag: str,
    favorite_car: str,
) -> None:
    message = EmailMessage()
    message["Subject"] = "New player account - Midnight Suki Society"
    message["From"] = SMTP_SENDER_EMAIL
    message["To"] = FOUNDER_EMAIL
    message["Reply-To"] = signup_email
    body = [
        "A new player account was created for Midnight Suki Society.",
        "",
        f"Email: {signup_email}",
        f"Gamer tag: {gamer_tag}",
        f"Go-to ride: {favorite_car}",
    ]
    message.set_content("\n".join(body))

    send_gmail_message(message)


def send_password_reset_email(recipient_email: str, reset_code: str) -> None:
    message = EmailMessage()
    message["Subject"] = "Password reset - Midnight Suki Society"
    message["From"] = SMTP_SENDER_EMAIL
    message["To"] = recipient_email
    message.set_content(
        "\n".join(
            (
                "Use this one-time code to reset your Midnight Suki Society password:",
                "",
                reset_code,
                "",
                "The code expires in 15 minutes. If you did not request it, ignore this email.",
            )
        )
    )
    send_gmail_message(message)


def send_application_email(application: dict) -> None:
    message = EmailMessage()
    message["Subject"] = (
        f"[MSS Club Application] {application['in_game_name']} — "
        f"{application['go_to_ride']} (Age {application['age']})"
    )
    message["From"] = SMTP_SENDER_EMAIL
    message["To"] = FOUNDER_EMAIL
    message["Reply-To"] = application["applicant_email"]
    message.set_content(
        "\n".join(
            (
                "OFFICIAL CLUB APPLICATION",
                "",
                "PLAYER ACCOUNT",
                f"Email: {application['applicant_email']}",
                f"CPM2 Gamer Tag: {application['gamer_tag']}",
                f"Go-To Ride: {application['go_to_ride']}",
                "",
                "REQUIREMENTS",
                f"Full Name: {application['applicant_name']}",
                f"Age: {application['age']}",
                "Active player and participates in meets/events: "
                f"{'Yes' if application['active_player_agreed'] else 'No'}",
                "Respectful conduct agreement: "
                f"{'Yes' if application['respectful_conduct_agreed'] else 'No'}",
                "Teamwork and admin/host instructions agreement: "
                f"{'Yes' if application['teamwork_agreed'] else 'No'}",
                "",
                "MEMBER PROFILE",
                f"In-Game Name: {application['in_game_name']}",
                f"GC Nickname: {application['gc_nickname']}",
                f"Favorite Activity: {application['favorite_activity']}",
                f"Usual Play Schedule: {application['play_schedule']}",
                f"Anything Else: {application['notes'] or 'None provided'}",
                "Group chat participation agreement: "
                f"{'Yes' if application['group_chat_agreed'] else 'No'}",
                "Main account confirmation: "
                f"{'Yes' if application['main_account_confirmed'] else 'No'}",
                "",
                "VERIFICATION DETAILS",
                f"Facebook Profile: {application['facebook_profile_url']}",
                f"Contact Number: {application['contact_number']}",
                f"Valid ID Type: {application['id_type']}",
                "Can present ID privately to an admin: "
                f"{'Yes' if application['id_agreed'] else 'No'}",
                "No ID photos were submitted through this form.",
                "",
                "AGREEMENT TIMESTAMP",
                "Understands rule violations may result in warning, suspension, or removal: "
                f"{'Yes' if application['final_reminder_agreed'] else 'No'}",
                f"Agreed at (UTC): {application['agreement_timestamp']}",
            )
        )
    )

    send_gmail_message(message)


@app.post("/api/apply")
@api_member_required
def api_apply():
    if not valid_api_csrf_token():
        return jsonify(error="Your form session expired. Reload the page and try again."), 403

    account = {
        "id": g.member_account["id"],
        "email": session.get("user_email", ""),
        "gamer_tag": session.get("gamer_tag", ""),
        "favorite_car": session.get("go_to_ride", ""),
    }
    application, error = normalize_application_payload(
        request.get_json(silent=True),
        account,
    )
    if error is not None or application is None:
        return jsonify(error=error or "Please complete every application field."), 400

    now = datetime.now(timezone.utc)
    application["created_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    application["agreement_timestamp"] = now.strftime("%Y-%m-%d %H:%M:%S UTC")
    application["car_build"] = application["go_to_ride"]
    account_id = g.member_account["id"]
    try:
        with get_db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_member = connection.execute(
                "SELECT 1 FROM members WHERE gamer_tag = ? OR account_id = ?",
                (application["in_game_name"], account_id),
            ).fetchone()
            if existing_member:
                return jsonify(
                    error="Your account is already on the crew roster."
                ), 409
            existing_application = connection.execute(
                """
                SELECT status FROM applications
                WHERE account_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (account_id,),
            ).fetchone()
            if existing_application and existing_application["status"] != "declined":
                return jsonify(
                    error="You already have an application under review or approved."
                ), 409
            recent_submissions = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM applications
                WHERE account_id = ? AND created_at >= ?
                """,
                (
                    account_id,
                    (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                ),
            ).fetchone()["count"]
            if recent_submissions >= APPLICATION_RATE_LIMIT:
                return jsonify(
                    error="You have submitted several applications recently. Please try again later."
                ), 429
            cursor = connection.execute(
                """
                INSERT INTO applications (
                    account_id, applicant_name, car_build, applicant_email,
                    favorite_activity, play_schedule, notes, created_at,
                    age, in_game_name, gc_nickname, active_player_agreed,
                    respectful_conduct_agreed, teamwork_agreed, group_chat_agreed,
                    main_account_confirmed, facebook_profile_url, contact_number,
                    id_type, id_agreed, final_reminder_agreed, agreement_timestamp,
                    account_gamer_tag, go_to_ride
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    account_id,
                    application["applicant_name"],
                    application["car_build"],
                    application["applicant_email"],
                    application["favorite_activity"],
                    application["play_schedule"],
                    application["notes"],
                    application["created_at"],
                    application["age"],
                    application["in_game_name"],
                    application["gc_nickname"],
                    int(application["active_player_agreed"]),
                    int(application["respectful_conduct_agreed"]),
                    int(application["teamwork_agreed"]),
                    int(application["group_chat_agreed"]),
                    int(application["main_account_confirmed"]),
                    application["facebook_profile_url"],
                    application["contact_number"],
                    application["id_type"],
                    int(application["id_agreed"]),
                    int(application["final_reminder_agreed"]),
                    application["agreement_timestamp"],
                    application["gamer_tag"],
                    application["go_to_ride"],
                ),
            )
            application_id = cursor.fetchone()["id"]
    except DATABASE_ERROR_TYPES:
        app.logger.exception("Unable to save a club application.")
        return jsonify(error="We couldn't save your application. Please try again later."), 500

    application["id"] = application_id
    email_sent = False
    try:
        send_application_email(application)
        email_sent = True
    except RuntimeError:
        app.logger.error(
            "Application %s was saved, but email configuration is unavailable.",
            application_id,
        )
    except (OSError, smtplib.SMTPException):
        app.logger.exception(
            "Application %s was saved, but the founder email could not be sent.",
            application_id,
        )

    if email_sent:
        try:
            with get_db() as connection:
                connection.execute(
                    "UPDATE applications SET email_sent_at = ? WHERE id = ?",
                    (
                        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        application_id,
                    ),
                )
        except DATABASE_ERROR_TYPES:
            app.logger.exception(
                "Application %s was emailed, but its delivery status could not be saved.",
                application_id,
            )
            return jsonify(
                error="Your application was emailed, but we couldn't update its status. Please contact the club."
            ), 500

    if email_sent:
        message = "Your application was sent to the club. Thanks for applying!"
    else:
        return jsonify(
            error=(
                "Your application was saved, but we couldn't email it right now. "
                "Please try again later or contact the club."
            ),
            saved=True,
            email_sent=False,
        ), 500
    return jsonify(message=message, email_sent=email_sent), 200


@app.get("/")
def auth_home():
    return home()


@app.get("/events")
def events_page():
    return redirect(url_for("home") + "#events")


@app.get("/membership")
def membership_page():
    if session.get("is_founder"):
        return redirect(url_for("inbox"))
    return redirect(url_for("home") + "#join")


@app.get("/marketplace")
def marketplace_page():
    with get_db() as connection:
        listings = connection.execute(
            """
            SELECT id, gamer_tag, title, description, country,
                   currency, price_amount, contact_email, created_at
            FROM marketplace_listings
            ORDER BY id DESC
            """
        ).fetchall()
    listings = [dict(listing) for listing in listings]
    for listing in listings:
        listing["display_price"] = (
            f"{Decimal(listing['price_amount']):,.2f}"
        )
    return render_template(
        "marketplace.html",
        listings=listings,
        marketplace_countries=MARKETPLACE_COUNTRIES,
        marketplace_currencies=MARKETPLACE_CURRENCIES,
        persistent_marketplace=not ON_VERCEL or USE_POSTGRES,
        csrf_token=csrf_token(),
    )


@app.post("/marketplace/listings")
@member_required
def create_marketplace_listing():
    if not valid_csrf_token():
        flash("Your listing form expired. Reload the page and try again.", "error")
        return redirect(url_for("marketplace_page"))

    if ON_VERCEL and not USE_POSTGRES:
        flash(
            "Marketplace listings need a persistent PostgreSQL DATABASE_URL in "
            "Vercel. Configure it before publishing a listing.",
            "error",
        )
        return redirect(url_for("marketplace_page"))

    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    country_choice = request.form.get("country", "").strip()
    country = (
        request.form.get("other_country", "").strip()
        if country_choice == "Other"
        else country_choice
    )
    currency = request.form.get("currency", "").strip().upper()
    price_amount = request.form.get("price_amount", "").strip()
    contact_email = request.form.get("contact_email", "").strip().casefold()
    allowed_countries = {name for name, _ in MARKETPLACE_COUNTRIES} - {"Other"}
    valid_country = (
        country_choice in allowed_countries
        or (
            country_choice == "Other"
            and 1 <= len(country) <= 80
            and not any(ord(character) < 32 or ord(character) == 127 for character in country)
        )
    )

    try:
        price = Decimal(price_amount)
    except InvalidOperation:
        price = Decimal("0")

    if (
        not title
        or len(title) > 80
        or not description
        or len(description) > 500
        or not valid_country
        or currency not in MARKETPLACE_CURRENCIES
        or not re.fullmatch(r"(?:0|[1-9]\d{0,8})(?:\.\d{1,2})?", price_amount)
        or price <= 0
        or not valid_email(contact_email)
        or request.form.get("publish_email") != "on"
    ):
        flash(
            "Check the car name, description, country, currency, price, and public "
            "contact email.",
            "error",
        )
        return redirect(url_for("marketplace_page"))

    with get_db() as connection:
        connection.execute(
            """
            INSERT INTO marketplace_listings (
                account_id, gamer_tag, title, description, country,
                currency, price_amount, contact_email
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                g.member_account["id"],
                g.member_account["gamer_tag"],
                title,
                description,
                country,
                currency,
                format(price, "f"),
                contact_email,
            ),
        )

    flash("Your CPM 2 car listing is live.", "success")
    return redirect(url_for("marketplace_page"))


@app.get("/favicon.ico")
@app.get("/favicon.png")
@app.get("/favicon.svg")
def favicon():
    return redirect(url_for("static", filename="favicon.svg"))


@app.get("/healthz")
def health_check():
    with get_db() as connection:
        connection.execute("SELECT 1")
    return {
        "status": "ok",
        "deployment_commit": os.environ.get("VERCEL_GIT_COMMIT_SHA", "unknown"),
        "wsgi_wrapper": type(app.wsgi_app).__name__,
    }


@app.errorhandler(404)
def log_not_found(error):
    environ = request.environ
    route = request.url_rule.rule if request.url_rule is not None else None
    endpoint = request.endpoint
    app.logger.warning(
        "404 method=%s original_PATH_INFO=%r original_QUERY_STRING=%r "
        "PATH_INFO=%r QUERY_STRING=%r matched_route=%r endpoint=%r",
        request.method,
        environ.get("vercel.original_path_info", environ.get("PATH_INFO", "")),
        environ.get("vercel.original_query_string", environ.get("QUERY_STRING", "")),
        environ.get("PATH_INFO", ""),
        environ.get("QUERY_STRING", ""),
        route,
        endpoint,
    )
    return error


@app.get("/api/events")
def api_events():
    with get_db() as connection:
        rsvp_rows = connection.execute(
            """
            SELECT event_id, COUNT(*) AS count
            FROM rsvps
            WHERE status != 'declined'
            GROUP BY event_id
            """
        ).fetchall()
    rsvp_counts = {row["event_id"]: row["count"] for row in rsvp_rows}
    return jsonify(
        [api_event(event, rsvp_counts.get(event["id"], 0)) for event in get_events()]
    )


@app.post("/api/events")
@founder_required
def api_create_event():
    if not valid_api_csrf_token():
        return jsonify(error="Invalid or missing CSRF token."), 403
    event, error = normalize_event_payload(request.get_json(silent=True))
    if error:
        return jsonify(error=error), 400

    event_id = secrets.token_hex(12)
    with get_db() as connection:
        sort_order = connection.execute(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 AS sort_order FROM events"
        ).fetchone()["sort_order"]
        connection.execute(
            """
            INSERT INTO events
                (id, date, title, location, description, tag, sort_order, icon)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                event["date"],
                event["title"],
                event["location"],
                event["description"],
                event["tag"],
                sort_order,
                event["icon"],
            ),
        )
    return jsonify(api_event({"id": event_id, **event, "sort_order": sort_order})), 201


@app.put("/api/events/<event_id>")
@founder_required
def api_update_event(event_id):
    if not valid_api_csrf_token():
        return jsonify(error="Invalid or missing CSRF token."), 403
    event, error = normalize_event_payload(request.get_json(silent=True))
    if error:
        return jsonify(error=error), 400

    with get_db() as connection:
        existing = connection.execute(
            "SELECT id, sort_order FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if existing is None:
            return jsonify(error="Event not found."), 404
        connection.execute(
            """
            UPDATE events
            SET date = ?, title = ?, location = ?, description = ?, tag = ?, icon = ?
            WHERE id = ?
            """,
            (
                event["date"],
                event["title"],
                event["location"],
                event["description"],
                event["tag"],
                event["icon"],
                event_id,
            ),
        )
    return jsonify(api_event({"id": event_id, **event, "sort_order": existing["sort_order"]}))


@app.delete("/api/events/<event_id>")
@founder_required
def api_delete_event(event_id):
    if not valid_api_csrf_token():
        return jsonify(error="Invalid or missing CSRF token."), 403
    with get_db() as connection:
        existing = connection.execute(
            "SELECT id FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if existing is None:
            return jsonify(error="Event not found."), 404
        connection.execute("DELETE FROM rsvps WHERE event_id = ?", (event_id,))
        connection.execute("DELETE FROM events WHERE id = ?", (event_id,))
    return "", 204


@app.get("/club")
def home():
    with get_db() as connection:
        members = connection.execute(
            "SELECT gamer_tag, favorite_car FROM members ORDER BY id DESC LIMIT 6"
        ).fetchall()
        member_count = connection.execute(
            "SELECT COUNT(*) AS count FROM members"
        ).fetchone()["count"]
        rsvp_rows = connection.execute(
            """
            SELECT event_id, COUNT(*) AS count
            FROM rsvps
            WHERE status != 'declined'
            GROUP BY event_id
            """
        ).fetchall()
        account_id = session.get("member_account_id")
        member_account = None
        if account_id is not None:
            row = connection.execute(
                """
                SELECT id, user_email AS email, gamer_tag,
                       go_to_ride AS favorite_car, session_version
                FROM users
                WHERE id = ?
                """,
                (account_id,),
            ).fetchone()
            if (
                row
                and session.get("session_version", 0) == row["session_version"]
            ):
                member_account = dict(row)
                sync_member_session(row)
            else:
                clear_member_session()

    rsvp_counts = {row["event_id"]: row["count"] for row in rsvp_rows}
    founder_account = bool(
        member_account
        and is_founder_email(member_account["email"])
    )
    return render_template(
        "index.html",
        events=get_events(),
        members=members,
        crew_count=member_count + len(FOUNDERS),
        rsvp_counts=rsvp_counts,
        preferred_activities=PREFERRED_ACTIVITIES,
        member_account=member_account,
        csrf_token=csrf_token(),
        founders=FOUNDERS,
        founder_account=founder_account,
        event_categories=EVENT_CATEGORIES,
    )


@app.get("/inbox")
@member_required
def inbox():
    if not is_founder_email(g.member_account["email"]):
        abort(403)

    status = request.args.get("status", "pending")
    request_type = request.args.get("type", "")
    event_id = request.args.get("event_id", "")
    if status not in ("pending", "approved", "declined", "all"):
        abort(400)
    if request_type not in ("", "application", "rsvp"):
        abort(400)

    applications = []
    rsvps = []
    with get_db() as connection:
        if request_type in ("", "application") and not event_id:
            application_filter = "" if status == "all" else " AND status = ?"
            parameters = () if status == "all" else (status,)
            applications = connection.execute(
                f"""
                SELECT id, status, created_at, applicant_name, age,
                       applicant_email, account_gamer_tag, go_to_ride,
                       in_game_name, gc_nickname, favorite_activity,
                       play_schedule, notes, facebook_profile_url,
                       contact_number, id_type, active_player_agreed,
                       respectful_conduct_agreed, teamwork_agreed,
                       group_chat_agreed, main_account_confirmed,
                       id_agreed, final_reminder_agreed, agreement_timestamp
                FROM applications
                WHERE 1 = 1{application_filter}
                ORDER BY created_at DESC, id DESC
                """,
                parameters,
            ).fetchall()

        if request_type in ("", "rsvp"):
            filters = []
            parameters = []
            if status != "all":
                filters.append("r.status = ?")
                parameters.append(status)
            if event_id:
                filters.append("r.event_id = ?")
                parameters.append(event_id)
            where_clause = (
                " WHERE " + " AND ".join(filters) if filters else ""
            )
            rsvps = connection.execute(
                f"""
                SELECT r.id, r.status, r.created_at, r.event_id, r.gamer_tag,
                       e.title AS event_title, e.date AS event_date,
                       COALESCE(
                           (SELECT u.user_email FROM users u
                            WHERE u.id = r.account_id
                               OR LOWER(u.gamer_tag) = LOWER(r.gamer_tag)
                            LIMIT 1), ''
                       ) AS email,
                       COALESCE(
                           (SELECT u.go_to_ride FROM users u
                            WHERE u.id = r.account_id
                               OR LOWER(u.gamer_tag) = LOWER(r.gamer_tag)
                            LIMIT 1),
                           (SELECT m.favorite_car FROM members m
                            WHERE m.account_id = r.account_id
                               OR LOWER(m.gamer_tag) = LOWER(r.gamer_tag)
                            LIMIT 1), ''
                       ) AS go_to_ride
                FROM rsvps r
                LEFT JOIN events e ON e.id = r.event_id
                {where_clause}
                ORDER BY r.created_at DESC, r.id DESC
                """,
                tuple(parameters),
            ).fetchall()

    requests = [
        {"type": "application", **dict(item)} for item in applications
    ] + [{"type": "rsvp", **dict(item)} for item in rsvps]
    requests.sort(
        key=lambda item: (item["created_at"] or "", item["id"]),
        reverse=True,
    )
    return render_template(
        "inbox.html",
        requests=requests,
        status_filter=status,
        type_filter=request_type,
        event_filter=event_id,
        events=get_events(),
        csrf_token=csrf_token(),
    )


@app.post("/inbox/<request_type>/<request_id>/<action>")
@member_required
def update_inbox_request(request_type, request_id, action):
    if not is_founder_email(g.member_account["email"]):
        abort(403)
    if not valid_csrf_token():
        flash("Your review form expired. Reload the inbox and try again.", "error")
        return redirect(url_for("inbox"))
    if request_type not in ("application", "rsvp") or action not in (
        "approve",
        "decline",
    ):
        abort(404)
    if not re.fullmatch(r"[1-9]\d*", request_id):
        abort(404)
    request_id = int(request_id)

    table = "applications" if request_type == "application" else "rsvps"
    with get_db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        item = connection.execute(
            f"SELECT id, status FROM {table} WHERE id = ?",
            (request_id,),
        ).fetchone()
        if item is None:
            abort(404)
        if item["status"] != "pending":
            flash("This request has already been reviewed.", "error")
            return redirect(url_for("inbox", status="pending"))

        if request_type == "application" and action == "approve":
            application = connection.execute(
                """
                SELECT account_id, in_game_name, go_to_ride
                FROM applications WHERE id = ?
                """,
                (request_id,),
            ).fetchone()
            existing_member = connection.execute(
                """
                SELECT account_id, gamer_tag FROM members
                WHERE account_id = ? OR LOWER(gamer_tag) = LOWER(?)
                """,
                (application["account_id"], application["in_game_name"]),
            ).fetchone()
            if existing_member and (
                existing_member["account_id"] != application["account_id"]
                or existing_member["gamer_tag"].casefold()
                != application["in_game_name"].casefold()
            ):
                flash(
                    "This application conflicts with an existing roster entry.",
                    "error",
                )
                return redirect(url_for("inbox", status="pending"))
            if existing_member is None:
                connection.execute(
                    """
                    INSERT INTO members (gamer_tag, favorite_car, account_id)
                    VALUES (?, ?, ?)
                    """,
                    (
                        application["in_game_name"],
                        application["go_to_ride"],
                        application["account_id"],
                    ),
                )

        connection.execute(
            f"UPDATE {table} SET status = ? WHERE id = ?",
            ("approved" if action == "approve" else "declined", request_id),
        )

    result = "approved" if action == "approve" else "declined"
    flash(f"The {request_type} request was {result}.", "success")
    return redirect(url_for("inbox", status="pending", type=request_type))


@app.get("/account/signup")
def account_signup_page():
    if session.get("member_account_id") is not None:
        return redirect(url_for("home"))
    return render_template("account.html", mode="signup", csrf_token=csrf_token())


def process_signup(api_request):
    payload = request.get_json(silent=True) if api_request else request.form
    if api_request and not isinstance(payload, dict):
        return jsonify(error="Submit signup details as a JSON object."), 400
    if not (
        valid_api_csrf_token() if api_request else valid_csrf_token()
    ):
        if api_request:
            return jsonify(error="Your signup form expired. Reload and try again."), 403
        flash("Your signup form expired. Reload the page and try again.", "error")
        return redirect(url_for("account_signup_page"))

    email = payload.get("email", "")
    gamer_tag = payload.get("gamer_tag", "")
    go_to_ride = payload.get("go_to_ride", payload.get("favorite_car", ""))
    password = payload.get("password", "")
    confirm_password = payload.get("confirm_password", "")
    founder_setup_token = payload.get("founder_setup_token", "")
    if not all(
        isinstance(value, str)
        for value in (
            email,
            gamer_tag,
            go_to_ride,
            password,
            confirm_password,
            founder_setup_token,
        )
    ):
        error = "Complete every signup field using text values."
        if api_request:
            return jsonify(error=error), 400
        flash(error, "error")
        return redirect(url_for("account_signup_page"))

    email = email.strip().casefold()
    gamer_tag = gamer_tag.strip()
    go_to_ride = go_to_ride.strip()
    founder_setup_token = founder_setup_token.strip()

    def reject(message, status=400, endpoint="account_signup_page"):
        if api_request:
            return jsonify(error=message), status
        flash(message, "error")
        return redirect(url_for(endpoint))

    if (
        not valid_email(email)
        or not gamer_tag
        or not go_to_ride
        or len(gamer_tag) > 24
        or len(go_to_ride) > 40
        or any(ord(character) < 32 or ord(character) == 127 for character in gamer_tag)
        or any(ord(character) < 32 or ord(character) == 127 for character in go_to_ride)
        or len(password) < PASSWORD_MIN_LENGTH
        or len(password) > 128
        or password != confirm_password
    ):
        return reject(
            "Check your email, gamer tag, go-to ride, and password. "
            "Passwords must match and contain at least 12 characters."
        )

    with get_db() as connection:
        existing_email = connection.execute(
            "SELECT 1 FROM users WHERE LOWER(user_email) = LOWER(?)",
            (email,),
        ).fetchone()
        existing_gamer_tag = connection.execute(
            """
            SELECT 1 FROM users WHERE LOWER(gamer_tag) = LOWER(?)
            UNION ALL
            SELECT 1 FROM members WHERE LOWER(gamer_tag) = LOWER(?)
            LIMIT 1
            """,
            (gamer_tag, gamer_tag),
        ).fetchone()

    if existing_email:
        return reject(
            "An account already uses that email. Sign in instead.",
            409,
            "account_login_page",
        )
    if email == FOUNDER_EMAIL:
        if ON_VERCEL and not USE_POSTGRES:
            return reject(
                "Founder signup needs a persistent PostgreSQL DATABASE_URL in Vercel.",
                503,
            )
        if not FOUNDER_SETUP_TOKEN:
            return reject(
                "Founder signup is disabled until FOUNDER_SETUP_TOKEN is configured.",
                503,
            )
        if not founder_setup_token or not secrets.compare_digest(
            founder_setup_token,
            FOUNDER_SETUP_TOKEN,
        ):
            return reject("A valid founder setup token is required.", 403)
    if existing_gamer_tag:
        return reject("That gamer tag is already in use. Choose another tag.", 409)

    try:
        with get_db() as connection:
            if email == FOUNDER_EMAIL:
                bootstrap = connection.execute(
                    "SELECT 1 FROM app_metadata WHERE key = ?",
                    ("founder_account_bootstrapped_v1",),
                ).fetchone()
                if bootstrap is not None:
                    return reject(
                        "The founder account has already been created. Sign in or reset its password.",
                        409,
                        "account_login_page",
                    )
            connection.execute(
                """
                INSERT INTO users
                    (user_email, gamer_tag, go_to_ride, password_hash)
                VALUES (?, ?, ?, ?)
                """,
                (
                    email,
                    gamer_tag,
                    go_to_ride,
                    generate_password_hash(password),
                ),
            )
            if email == FOUNDER_EMAIL:
                connection.execute(
                    """
                    INSERT INTO app_metadata (key, value)
                    VALUES (?, ?)
                    ON CONFLICT DO NOTHING
                    """,
                    ("founder_account_bootstrapped_v1", "1"),
                )
    except DATABASE_INTEGRITY_ERROR_TYPES:
        return reject("That email or gamer tag is already registered.", 409)

    success_message = "Your account is ready. Sign in to continue."
    try:
        send_signup_email(email, gamer_tag, go_to_ride)
        email_sent = True
    except RuntimeError:
        email_sent = False
        app.logger.error("Signup email is unavailable: GMAIL_APP_PASSWORD is not configured.")
    except (OSError, smtplib.SMTPException):
        email_sent = False
        app.logger.exception("Unable to email signup details to %s.", FOUNDER_EMAIL)

    if not email_sent:
        success_message = (
            "Your account is ready, but the club email could not be sent. "
            "Sign in to continue."
        )
    if api_request:
        return jsonify(
            message=success_message,
            email_sent=email_sent,
            verification_required=False,
            sign_in_url=url_for("account_login_page"),
        ), 201
    flash(success_message, "success" if email_sent else "error")
    return redirect(url_for("account_login_page"))


@app.post("/api/signup")
def api_signup():
    return process_signup(api_request=True)


@app.post("/account/signup")
def account_signup():
    return process_signup(api_request=False)


@app.get("/account/login")
def account_login_page():
    if session.get("member_account_id") is not None:
        return redirect(url_for("home"))
    return render_template("account.html", mode="login", csrf_token=csrf_token())


@app.get("/account/password-reset")
def account_password_reset_page():
    return render_template(
        "account.html",
        mode="password-reset",
        csrf_token=csrf_token(),
    )


@app.post("/account/password-reset")
def account_password_reset():
    if not valid_csrf_token():
        flash("Your password reset form expired. Reload the page and try again.", "error")
        return redirect(url_for("account_password_reset_page"))

    action = request.form.get("action")
    if action == "request":
        email = request.form.get("email", "")
        reset_code = None
        reset_account_id = None
        if isinstance(email, str):
            email = email.strip().casefold()
            if valid_email(email):
                now = datetime.now(timezone.utc)
                with get_db() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    account = connection.execute(
                        """
                        SELECT id, user_email AS email, password_reset_sent_at
                        FROM users
                        WHERE user_email = ?
                        """,
                        (email,),
                    ).fetchone()
                    if account is not None:
                        sent_at = account["password_reset_sent_at"]
                        last_sent = None
                        if sent_at:
                            try:
                                last_sent = datetime.strptime(
                                    sent_at, "%Y-%m-%d %H:%M:%S"
                                ).replace(tzinfo=timezone.utc)
                            except ValueError:
                                last_sent = None
                        if (
                            last_sent is None
                            or now - last_sent >= PASSWORD_RESET_RESEND_DELAY
                        ):
                            reset_account_id = account["id"]
                            reset_code = issue_password_reset(
                                connection,
                                reset_account_id,
                            )

        if reset_code and reset_account_id is not None:
            reset_delivery_failed = False
            try:
                send_password_reset_email(email, reset_code)
            except RuntimeError:
                app.logger.error(
                    "Password reset email is unavailable because email is not configured."
                )
                reset_delivery_failed = True
            except (OSError, smtplib.SMTPException):
                app.logger.exception("Unable to send a password reset email.")
                reset_delivery_failed = True
            if reset_delivery_failed:
                with get_db() as connection:
                    connection.execute(
                        """
                        UPDATE users
                        SET password_reset_token_hash = NULL,
                            password_reset_expires_at = NULL,
                            password_reset_sent_at = NULL
                        WHERE id = ? AND password_reset_token_hash = ?
                        """,
                        (
                            reset_account_id,
                            hashlib.sha256(reset_code.encode("utf-8")).hexdigest(),
                        ),
                    )

        flash(
            "If an account exists for that email, a password reset code will be sent.",
            "success",
        )
        return redirect(url_for("account_password_reset_page"))

    if action != "reset":
        flash("Choose a password reset action and try again.", "error")
        return redirect(url_for("account_password_reset_page"))

    email = request.form.get("email", "")
    reset_code = request.form.get("reset_code", "").strip()
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")
    if not all(
        isinstance(value, str)
        for value in (email, reset_code, new_password, confirm_password)
    ):
        flash("Complete all password reset fields.", "error")
        return redirect(url_for("account_password_reset_page"))

    email = email.strip().casefold()
    if (
        not valid_email(email)
        or not reset_code
        or len(reset_code) > 128
        or len(new_password) < PASSWORD_MIN_LENGTH
        or len(new_password) > 128
        or new_password != confirm_password
    ):
        flash(
            "Enter a valid email and reset code, and matching passwords of at least 12 characters.",
            "error",
        )
        return redirect(url_for("account_password_reset_page"))

    now_text = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    reset = False
    with get_db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        account = connection.execute(
            """
            SELECT id, password_reset_token_hash, password_reset_expires_at,
                   session_version
            FROM users
            WHERE user_email = ?
            """,
            (email,),
        ).fetchone()
        if (
            account
            and account["password_reset_token_hash"]
            and account["password_reset_expires_at"]
            and account["password_reset_expires_at"] > now_text
            and secrets.compare_digest(
                hashlib.sha256(reset_code.encode("utf-8")).hexdigest(),
                account["password_reset_token_hash"],
            )
        ):
            connection.execute(
                """
                UPDATE users
                SET password_hash = ?,
                    password_reset_token_hash = NULL,
                    password_reset_expires_at = NULL,
                    password_reset_sent_at = NULL,
                    session_version = session_version + 1
                WHERE id = ?
                """,
                (generate_password_hash(new_password), account["id"]),
            )
            reset = True

    if reset:
        session.clear()
        flash("Your password was reset. Sign in with your new password.", "success")
        return redirect(url_for("account_login_page"))

    flash("That email and reset code are invalid or expired.", "error")
    return redirect(url_for("account_password_reset_page"))


def process_signin(api_request):
    payload = request.get_json(silent=True) if api_request else request.form
    if api_request and not isinstance(payload, dict):
        return jsonify(error="Submit sign-in details as a JSON object."), 400
    if not (
        valid_api_csrf_token() if api_request else valid_csrf_token()
    ):
        if api_request:
            return jsonify(error="Your sign-in form expired. Reload and try again."), 403
        flash("Your sign-in form expired. Reload the page and try again.", "error")
        return redirect(url_for("account_login_page"))

    email = payload.get("email", "")
    password = payload.get("password", "")
    if not isinstance(email, str) or not isinstance(password, str):
        if api_request:
            return jsonify(error="Enter a valid email address and password."), 400
        flash("Enter a valid email address and password.", "error")
        return redirect(url_for("account_login_page"))
    email = email.strip().casefold()

    with get_db() as connection:
        account = connection.execute(
            """
            SELECT id, user_email AS email, gamer_tag,
                   go_to_ride AS favorite_car, password_hash, session_version
            FROM users
            WHERE user_email = ?
            """,
            (email,),
        ).fetchone()

    if (
        account is None
        or len(password) > 128
        or not check_password_hash(account["password_hash"], password)
    ):
        if api_request:
            return jsonify(error="Email or password is incorrect."), 401
        flash("Email or password is incorrect.", "error")
        return redirect(url_for("account_login_page"))

    set_member_session(account)
    redirect_url = url_for("home")
    message = "Welcome back!"
    if api_request:
        return jsonify(message=message, redirect_url=redirect_url), 200
    flash(message, "success")
    return redirect(redirect_url)


@app.post("/api/signin")
def api_signin():
    return process_signin(api_request=True)


@app.post("/account/login")
def account_login():
    return process_signin(api_request=False)


@app.post("/account/logout")
@member_required
def account_logout():
    if not valid_csrf_token():
        flash("Your sign-out form expired. Please try again.", "error")
        return redirect(url_for("home"))
    session.clear()
    flash("You have signed out.", "success")
    return redirect(url_for("auth_home"))


@app.post("/api/logout")
def api_logout():
    if not valid_api_csrf_token():
        return jsonify(error="Your sign-out form expired. Reload and try again."), 403
    session.clear()
    return jsonify(message="You have signed out."), 200


@app.post("/rsvp")
@member_required
def rsvp():
    if not valid_csrf_token():
        flash("Your RSVP form expired. Reload the page and try again.", "error")
        return redirect(url_for("home", _anchor="events"))

    event_id = request.form.get("event_id", "")
    gamer_tag = g.member_account["gamer_tag"]
    valid_event_ids = {event["id"] for event in get_events()}

    if event_id not in valid_event_ids:
        flash("Choose a valid meetup to RSVP to.", "error")
        return redirect(url_for("home", _anchor="events"))

    with get_db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing_rsvp = connection.execute(
            "SELECT status FROM rsvps WHERE event_id = ? AND LOWER(gamer_tag) = LOWER(?)",
            (event_id, gamer_tag),
        ).fetchone()
        if existing_rsvp and existing_rsvp["status"] != "declined":
            connection.execute(
                "DELETE FROM rsvps WHERE event_id = ? AND LOWER(gamer_tag) = LOWER(?)",
                (event_id, gamer_tag),
            )
            flash("Your RSVP was removed.", "success")
        else:
            if existing_rsvp:
                connection.execute(
                    "DELETE FROM rsvps WHERE event_id = ? AND LOWER(gamer_tag) = LOWER(?)",
                    (event_id, gamer_tag),
                )
            connection.execute(
                """
                INSERT INTO rsvps (event_id, gamer_tag, account_id, status)
                VALUES (?, ?, ?, 'pending')
                """,
                (event_id, gamer_tag, g.member_account["id"]),
            )
            flash("RSVP request saved. We'll see you there!", "success")
    return redirect(url_for("home", _anchor="events"))


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
