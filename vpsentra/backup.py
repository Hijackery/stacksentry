"""Зашифрованный экспорт и безопасное восстановление состояния VPSentra.

Формат файла — JSON с envelope: соль, nonce, iterations, ciphertext и HMAC.
Внутри зашифрован JSON с SQL-дампом state.db, whitelist конфигурации и
контрольной суммой SHA-256. Секреты и Telegram ID в экспорт не попадают.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import zlib
from dataclasses import asdict
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from . import __version__
from .settings import Settings

FORMAT_VERSION = 1
KDF_ITERATIONS = 200_000
NONCE_SIZE = 16
SALT_SIZE = 16
TAG_SIZE = 32
MAX_DUMP_SIZE = 64 * 1024 * 1024

RESTORE_TABLES: dict[str, tuple[str, ...]] = {
    "alert_state": ("key", "state", "changed_at", "notified_at", "escalated"),
    "alert_mutes": ("key", "until"),
    "alert_feedback": (
        "key",
        "false_positive_count",
        "last_false_positive_at",
    ),
    "alert_candidates": (
        "key",
        "state",
        "seen",
        "first_seen",
        "updated_at",
    ),
    "alert_outbox": (
        "dedupe_key",
        "state_key",
        "rule",
        "severity",
        "title",
        "detail",
        "resolve",
        "created_at",
        "attempts",
        "next_attempt",
        "sent_at",
        "last_error",
    ),
    "bot_meta": ("key", "value"),
}

CONFIG_KEYS = (
    "log_level",
    "services",
    "sudo_wrapper",
    "command_allowlist",
    "check_interval",
    "action_cooldown",
    "confirm_ttl",
    "command_timeout",
    "cpu_warn",
    "cpu_crit",
    "mem_warn",
    "mem_crit",
    "disk_warn",
    "disk_crit",
    "alert_cooldown",
    "alert_hysteresis",
    "expiring_soon_days",
    "disk_path",
    "alert_confirm_checks",
    "alert_recovery_checks",
    "log_json",
    "language",
    "panel_type",
    "panel_verify_tls",
    "panel_timeout",
    "panel_base_path",
    "panel_allow_insecure",
    "elevation_ttl",
    "totp_max_attempts",
    "totp_lockout",
    "require_2fa",
    "webapp_enabled",
    "webapp_host",
    "webapp_port",
    "webapp_public_origin",
    "webapp_session_ttl",
    "webapp_terminal_origin",
    "update_notify",
    "update_check_interval",
    "heartbeat_interval",
    "alert_quiet_start",
    "alert_quiet_end",
    "alert_notify_recovery",
    "alert_escalate_minutes",
    "inode_warn",
    "inode_crit",
    "check_failed_units",
    "check_failed_units_ignore",
    "check_tls",
    "check_tls_hosts",
    "check_backup_max_age_h",
    "check_http_urls",
    "check_dns_hosts",
    "check_smart",
    "inbound_traffic_warn_gb",
    "inbound_traffic_crit_gb",
)


class BackupError(ValueError):
    """Некорректный, повреждённый или чужой бэкап."""


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str, field: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except (ValueError, TypeError) as exc:
        raise BackupError(f"некорректный {field}") from exc


def _passphrase_bytes(passphrase: str) -> bytes:
    if len(passphrase) < 8 or len(passphrase) > 256:
        raise BackupError("пароль бэкапа должен быть от 8 до 256 символов")
    return passphrase.encode("utf-8")


def _derive(passphrase: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", _passphrase_bytes(passphrase), salt, iterations, dklen=64
    )


def _keystream(key: bytes, nonce: bytes, size: int) -> bytes:
    chunks: list[bytes] = []
    counter = 0
    produced = 0
    while produced < size:
        chunks.append(
            hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        )
        produced += 32
        counter += 1
    return b"".join(chunks)[:size]


def _xor(raw: bytes, stream: bytes) -> bytes:
    return bytes(left ^ right for left, right in zip(raw, stream, strict=True))


def _tag(mac_key: bytes, header: bytes, ciphertext: bytes) -> bytes:
    return hmac.new(mac_key, header + ciphertext, hashlib.sha256).digest()


def config_snapshot(settings: Settings) -> dict[str, Any]:
    data = asdict(settings)
    return {
        key: list(data[key]) if isinstance(data[key], tuple) else data[key]
        for key in CONFIG_KEYS
        if key in data
    }


def _checksum(body: dict[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def make_payload(dump: str, settings: Settings) -> dict[str, Any]:
    body = {
        "format": FORMAT_VERSION,
        "app": __version__,
        "created_at": time.time(),
        "dump": _b64(zlib.compress(dump.encode("utf-8"), 9)),
        "config": config_snapshot(settings),
    }
    body["sha256"] = _checksum(body)
    return body


def encrypt_payload(payload: dict[str, Any], passphrase: str) -> str:
    plaintext = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    salt = secrets.token_bytes(SALT_SIZE)
    nonce = secrets.token_bytes(NONCE_SIZE)
    key = _derive(passphrase, salt, KDF_ITERATIONS)
    ciphertext = _xor(plaintext, _keystream(key[:32], nonce, len(plaintext)))
    prefix = {
        "v": FORMAT_VERSION,
        "alg": "pbkdf2-hmac-sha256-hmac-ctr",
        "iter": KDF_ITERATIONS,
        "salt": _b64(salt),
        "nonce": _b64(nonce),
    }
    envelope = {
        **prefix,
        "data": _b64(ciphertext),
        "tag": _b64(_tag(key[32:], _header(prefix), ciphertext)),
    }
    return json.dumps(envelope, sort_keys=True)


def envelope_header(envelope: dict[str, Any]) -> dict[str, Any]:
    return {
        "v": envelope.get("v"),
        "alg": envelope.get("alg"),
        "iter": envelope.get("iter"),
        "salt": envelope.get("salt"),
        "nonce": envelope.get("nonce"),
    }


def _header(header: dict[str, Any]) -> bytes:
    return json.dumps(header, sort_keys=True).encode("ascii")


def decrypt_payload(envelope_text: str, passphrase: str) -> dict[str, Any]:
    try:
        envelope = json.loads(envelope_text)
    except (ValueError, TypeError) as exc:
        raise BackupError("некорректный файл бэкапа") from exc
    if not isinstance(envelope, dict):
        raise BackupError("некорректный файл бэкапа")
    if envelope.get("v") != FORMAT_VERSION or envelope.get("alg") != (
        "pbkdf2-hmac-sha256-hmac-ctr"
    ):
        raise BackupError("неподдерживаемый формат бэкапа")
    iterations = envelope.get("iter")
    if not isinstance(iterations, int) or not 100_000 <= iterations <= 2_000_000:
        raise BackupError("некорректные параметры шифрования")
    salt = _unb64(str(envelope.get("salt", "")), "соль")
    nonce = _unb64(str(envelope.get("nonce", "")), "nonce")
    ciphertext = _unb64(str(envelope.get("data", "")), "данные")
    tag = _unb64(str(envelope.get("tag", "")), "подпись")
    if len(salt) != SALT_SIZE or len(nonce) != NONCE_SIZE or len(tag) != TAG_SIZE:
        raise BackupError("некорректные параметры шифрования")
    key = _derive(passphrase, salt, iterations)
    expected = _tag(key[32:], _header(envelope_header(envelope)), ciphertext)
    if not hmac.compare_digest(expected, tag):
        raise BackupError("неверный пароль или повреждённый бэкап")
    plaintext = _xor(ciphertext, _keystream(key[:32], nonce, len(ciphertext)))
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise BackupError("не удалось прочитать бэкап") from exc
    if not isinstance(payload, dict) or payload.get("format") != FORMAT_VERSION:
        raise BackupError("неподдерживаемый формат бэкапа")
    supplied = payload.pop("sha256", None)
    if not isinstance(supplied, str):
        raise BackupError("контрольная сумма бэкапа не совпала")
    try:
        checksum_ok = hmac.compare_digest(
            supplied.encode("utf-8"), _checksum(payload).encode("utf-8")
        )
    except (TypeError, UnicodeError):
        checksum_ok = False
    if not checksum_ok:
        raise BackupError("контрольная сумма бэкапа не совпала")
    return payload


def _safe_dump_authorizer(
    action: int,
    arg1: str | None,
    arg2: str | None,
    dbname: str | None,
    source: str | None,
) -> int:
    """Не даём дампу подключать чужие файлы и вызывать load_extension."""
    attach = getattr(sqlite3, "SQLITE_ATTACH", 24)
    detach = getattr(sqlite3, "SQLITE_DETACH", 25)
    function = getattr(sqlite3, "SQLITE_FUNCTION", 31)
    if action in {attach, detach}:
        return sqlite3.SQLITE_DENY
    if action == function and str(arg2 or "").lower() == "load_extension":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def load_dump(payload: dict[str, Any]) -> sqlite3.Connection:
    compressed = _unb64(str(payload.get("dump", "")), "дамп")
    try:
        dump = zlib.decompress(compressed).decode("utf-8")
    except (zlib.error, UnicodeError) as exc:
        raise BackupError("не удалось прочитать дамп") from exc
    if len(dump) > MAX_DUMP_SIZE:
        raise BackupError("дамп слишком большой")
    conn = sqlite3.connect(":memory:")
    try:
        conn.set_authorizer(_safe_dump_authorizer)
        conn.executescript(dump)
        check = conn.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise BackupError("дамп не прошёл проверку целостности")
        for table in RESTORE_TABLES:
            found = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not found:
                raise BackupError(f"в бэкапе нет таблицы {table}")
    except sqlite3.Error as exc:
        conn.close()
        raise BackupError("повреждённый дамп state.db") from exc
    return conn


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in RESTORE_TABLES
    }


def config_diff(payload: dict[str, Any], settings: Settings) -> list[dict[str, Any]]:
    current = config_snapshot(settings)
    stored = payload.get("config")
    if not isinstance(stored, dict):
        raise BackupError("в бэкапе нет конфигурации")
    return [
        {"key": key, "was": str(current.get(key)), "now": str(stored.get(key))}
        for key in CONFIG_KEYS
        if key in stored and str(current.get(key)) != str(stored.get(key))
    ]


def collect_restore_rows(
    conn: sqlite3.Connection,
) -> dict[str, list[tuple[Any, ...]]]:
    rows: dict[str, list[tuple[Any, ...]]] = {}
    for table, columns in RESTORE_TABLES.items():
        names = ", ".join(columns)
        rows[table] = list(conn.execute(f"SELECT {names} FROM {table}").fetchall())
    return rows


def s3_configured(settings: Settings) -> bool:
    return bool(
        settings.backup_s3_endpoint
        and settings.backup_s3_bucket
        and settings.backup_s3_access_key
        and settings.backup_s3_secret_key
    )


def s3_object_key(settings: Settings, filename: str) -> str:
    safe_name = "".join(
        char if char.isalnum() or char in "-_." else "_" for char in filename
    )[:120]
    prefix = settings.backup_s3_prefix.strip("/")
    return f"{prefix}/{time.strftime('%Y%m%d')}/{safe_name}" if prefix else safe_name


def _s3_signature(
    settings: Settings, method: str, canonical_uri: str, payload_hash: str
) -> tuple[str, str]:
    moment = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    datestamp = moment[:8]
    host = urlsplit(settings.backup_s3_endpoint).netloc
    headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{moment}\n"
    signed = "host;x-amz-content-sha256;x-amz-date"
    canonical = f"{method}\n{canonical_uri}\n\n{headers}\n{signed}\n{payload_hash}"
    scope = f"{datestamp}/{settings.backup_s3_region}/s3/aws4_request"
    to_sign = "\n".join(
        (
            "AWS4-HMAC-SHA256",
            moment,
            scope,
            hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )
    )
    date_key = hmac.new(
        ("AWS4" + settings.backup_s3_secret_key).encode("utf-8"),
        datestamp.encode("ascii"),
        hashlib.sha256,
    ).digest()
    region_key = hmac.new(
        date_key, settings.backup_s3_region.encode("utf-8"), hashlib.sha256
    ).digest()
    service_key = hmac.new(region_key, b"s3", hashlib.sha256).digest()
    signing_key = hmac.new(service_key, b"aws4_request", hashlib.sha256).digest()
    signature = hmac.new(
        signing_key, to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    authorization = (
        "AWS4-HMAC-SHA256 "
        f"Credential={settings.backup_s3_access_key}/{scope}, "
        f"SignedHeaders={signed}, Signature={signature}"
    )
    return authorization, moment


async def s3_put(settings: Settings, key: str, raw: bytes) -> str:
    if not s3_configured(settings):
        raise BackupError("S3-хранилище не настроено")
    payload_hash = hashlib.sha256(raw).hexdigest()
    canonical_uri = f"/{settings.backup_s3_bucket}/{quote(key, safe='/')}"
    authorization, moment = _s3_signature(settings, "PUT", canonical_uri, payload_hash)
    url = settings.backup_s3_endpoint.rstrip("/") + canonical_uri
    headers = {
        "Authorization": authorization,
        "X-Amz-Date": moment,
        "X-Amz-Content-Sha256": payload_hash,
    }
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.put(url, content=raw, headers=headers)
    except httpx.HTTPError as exc:
        raise BackupError("не удалось загрузить бэкап в S3") from exc
    if response.status_code >= 300:
        raise BackupError(f"S3 вернул ошибку {response.status_code}")
    return url


async def telegram_send(settings: Settings, filename: str, raw: bytes) -> None:
    if not settings.admin_ids:
        raise BackupError("нет администратора для отправки бэкапа")
    url = (
        settings.telegram_api_url.rstrip("/") + "/bot" + settings.telegram_token
    ) + "/sendDocument"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                url,
                data={"chat_id": str(settings.admin_ids[0])},
                files={"document": (filename, raw, "application/json")},
            )
    except httpx.HTTPError as exc:
        raise BackupError("не удалось отправить бэкап в Telegram") from exc
    if response.status_code >= 300:
        raise BackupError(f"Telegram вернул ошибку {response.status_code}")
