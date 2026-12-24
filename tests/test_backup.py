"""Тесты зашифрованного бэкапа и доставки."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
import respx
from httpx import Response

from vpsentra.backup import (
    RESTORE_TABLES,
    BackupError,
    collect_restore_rows,
    config_diff,
    config_snapshot,
    decrypt_payload,
    encrypt_payload,
    load_dump,
    make_payload,
    s3_configured,
    s3_object_key,
    s3_put,
    table_counts,
    telegram_send,
)
from vpsentra.settings import Settings
from vpsentra.storage import Storage

PASS = "correct horse battery"


def test_encrypt_decrypt_roundtrip_and_integrity(
    make_settings: Callable[..., Settings],
) -> None:
    settings = make_settings()
    payload = make_payload("CREATE TABLE bot_meta(key TEXT, value TEXT);", settings)
    envelope = encrypt_payload(payload, PASS)
    assert "secret-token" not in envelope
    assert "AAconftest" not in envelope
    restored = decrypt_payload(envelope, PASS)
    assert restored["dump"] == payload["dump"]
    assert restored["config"] == payload["config"]

    with pytest.raises(BackupError, match="неверный пароль"):
        decrypt_payload(envelope, "wrong passphrase")
    with pytest.raises(BackupError, match="от 8 до 256"):
        encrypt_payload(payload, "short")

    broken = json.loads(envelope)
    broken["data"] = "a" * len(broken["data"])
    with pytest.raises(BackupError, match="неверный пароль|повреждённый"):
        decrypt_payload(json.dumps(broken), PASS)

    tampered = make_payload("SELECT 1;", settings)
    tampered["created_at"] = 0.0
    with pytest.raises(BackupError, match="контрольная сумма"):
        decrypt_payload(encrypt_payload(tampered, PASS), PASS)


def test_config_snapshot_has_no_secrets(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(
        panel_api_token="secret-token",
        telegram_token="123456789:AAconftest",
        totp_secret="JBSWY3DPEHPK3PXP",
        webapp_secret="x" * 40,
        webapp_metrics_token="metrics-secret",
        backup_s3_secret_key="s3-secret",
        extra={"CUSTOM_SECRET": "leak"},
    )
    snapshot = config_snapshot(settings)
    text = json.dumps(snapshot)
    for secret in (
        "secret-token",
        "AAconftest",
        "JBSWY3DPEHPK3PXP",
        "metrics-secret",
        "s3-secret",
        "leak",
    ):
        assert secret not in text


def test_load_dump_rejects_attach_and_keeps_normal_dump(
    storage: Storage, make_settings: Callable[..., Settings]
) -> None:
    settings = make_settings()
    malicious = make_payload("ATTACH DATABASE '/etc/passwd' AS stolen;", settings)
    with pytest.raises(BackupError):
        load_dump(malicious)

    storage.set_alert_state("rule:cpu", "warning", changed_at=100.0)
    good = load_dump(make_payload(storage.snapshot_sql(), settings))
    try:
        assert table_counts(good)["alert_state"] == 1
    finally:
        good.close()


def test_dump_restore_rows_and_diff(
    storage: Storage, make_settings: Callable[..., Settings]
) -> None:
    settings = make_settings()
    storage.set_alert_state("rule:cpu", "warning", changed_at=100.0)
    storage.set_meta("mode", "test")
    payload = make_payload(storage.snapshot_sql(), settings)
    source = load_dump(payload)
    try:
        counts = table_counts(source)
        assert counts["alert_state"] == 1
        assert counts["bot_meta"] == 1
        rows = collect_restore_rows(source)
        assert rows["alert_state"][0][0] == "rule:cpu"
    finally:
        source.close()

    assert config_diff(payload, make_settings(cpu_warn=99.0)) == [
        {"key": "cpu_warn", "was": "99.0", "now": "80.0"}
    ]

    storage.set_alert_state("rule:cpu", "critical", changed_at=200.0)
    storage.apply_backup_rows(rows, RESTORE_TABLES)
    assert storage.list_alert_states()[0]["state"] == "warning"


async def test_s3_and_telegram_delivery(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(
        backup_s3_endpoint="https://s3.example.com",
        backup_s3_bucket="backups",
        backup_s3_access_key="access",
        backup_s3_secret_key="secret",
    )
    assert s3_configured(settings)
    assert s3_object_key(settings, "backup.json").endswith("/backup.json")
    with respx.mock:
        route = respx.put("https://s3.example.com/backups/vpsentra/backup.json")
        route.mock(return_value=Response(200))
        url = await s3_put(settings, "vpsentra/backup.json", b"data")
        assert url.endswith("/backups/vpsentra/backup.json")
        assert "Authorization" in route.calls[0].request.headers
        assert "secret" not in str(route.calls[0].request.headers["Authorization"])

    with respx.mock:
        route = respx.post(
            "https://api.telegram.org/bot123456789:AAconftest/sendDocument"
        )
        route.mock(return_value=Response(200, json={"ok": True}))
        await telegram_send(settings, "backup.json", b"data")
        assert (
            route.calls[0]
            .request.headers["content-type"]
            .startswith("multipart/form-data")
        )

    with respx.mock:
        respx.post(
            "https://api.telegram.org/bot123456789:AAconftest/sendDocument"
        ).mock(return_value=Response(403))
        with pytest.raises(BackupError, match="Telegram"):
            await telegram_send(settings, "backup.json", b"data")


async def test_s3_requires_configuration(
    make_settings: Callable[..., Settings],
) -> None:
    settings = make_settings()
    assert not s3_configured(settings)
    with pytest.raises(BackupError, match="не настроено"):
        await s3_put(settings, "x", b"data")
