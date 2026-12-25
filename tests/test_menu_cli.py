"""Консольная панель `vpsentra-menu`: показ настроек, проверки, белый список.

Меню — точка, где админ правит `.env` руками терминала, поэтому проверяем
и маскировку секретов, и отказы на «мусорные» значения, и совпадение списка
редактируемых ключей с `.env.example`.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import Any, cast

import pytest

from vpsentra.settings import BASE_DIR

MENU = BASE_DIR / "install" / "vpsentra-menu"
ENV_EXAMPLE = BASE_DIR / ".env.example"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")


def _run(*args: str, env_file: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if env_file is not None:
        env["ENV_FILE"] = str(env_file)
        env["PREFIX"] = str(env_file.parent)
    return subprocess.run(
        ["bash", str(MENU), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=env,
    )


def test_menu_help_lists_commands() -> None:
    result = _run("--help")
    assert result.returncode == 0, result.stderr
    for command in ("show", "keys", "set", "restart", "logs", "update", "uninstall"):
        assert command in result.stdout, command


def test_menu_is_syntactically_valid() -> None:
    subprocess.run(["bash", "-n", str(MENU)], check=True, timeout=30)


def test_editable_keys_exist_in_env_example() -> None:
    """Нельзя предлагать правку ключа, которого нет в примере конфигурации."""
    result = _run("keys")
    assert result.returncode == 0, result.stderr
    editable = {line.strip() for line in result.stdout.splitlines() if line.strip()}

    example = {
        line.split("=", 1)[0]
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.strip().startswith("#")
    }
    unknown = sorted(editable - example)
    assert not unknown, f"меню предлагает ключи, которых нет в .env.example: {unknown}"


def test_show_masks_secrets(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TELEGRAM_BOT_TOKEN=123456789:AAsupersecretvalue\n"
        "PANEL_API_TOKEN=panelsecret1234\n"
        "PANEL_URL=https://panel.example.com:2053\n",
        encoding="utf-8",
    )

    result = _run("show", env_file=env_file)

    assert result.returncode == 0, result.stderr
    assert "AAsupersecretvalue" not in result.stdout
    assert "panelsecret1234" not in result.stdout
    assert "123456" in result.stdout  # префикс виден для сверки
    assert "https://panel.example.com:2053" in result.stdout


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("LOG_LEVEL", "INFO"),
        ("CHECK_INTERVAL", "60"),
        ("PANEL_VERIFY_TLS", "true"),
        ("PANEL_URL", "https://panel.example.com:2053"),
        ("TELEGRAM_ADMIN_IDS", "111,222"),
        ("CPU_WARN", "85"),
    ],
)
def test_check_accepts_valid_values(key: str, value: str) -> None:
    result = _run("check", key, value)
    assert result.returncode == 0, result.stderr
    assert "корректно" in result.stdout


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("LOG_LEVEL", "TRACE"),
        ("CHECK_INTERVAL", "пять"),
        ("PANEL_URL", "panel.example.com"),
        ("TELEGRAM_ADMIN_IDS", "не-id"),
        ("PANEL_VERIFY_TLS", "maybe"),
        ("CPU_WARN", "85%"),
    ],
)
def test_check_rejects_broken_values(key: str, value: str) -> None:
    result = _run("check", key, value)
    assert result.returncode != 0
    assert "✗" in result.stderr


def test_check_rejects_unknown_key() -> None:
    result = _run("check", "SECRET_OVERRIDE", "1")
    assert result.returncode != 0
    assert "менять нельзя" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="под root меню реально правит .env")
def test_set_requires_root(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("LOG_LEVEL=INFO\n", encoding="utf-8")

    result = _run("set", "LOG_LEVEL", "DEBUG", env_file=env_file)

    assert result.returncode != 0
    assert "Нужен root" in result.stderr
    assert "DEBUG" not in env_file.read_text(encoding="utf-8")


def test_set_rejects_unknown_key_even_as_root_message(tmp_path: Path) -> None:
    """Незнакомый ключ отсекается раньше прав и записи."""
    result = _run("set", "TELEGRAM_TOKEN_WRONG", "x", env_file=tmp_path / ".env")
    assert result.returncode != 0
    assert re.search(r"Нужен root|менять нельзя", result.stderr)


def test_show_masks_short_secret_entirely(tmp_path: Path) -> None:
    """Короткий токен нельзя показывать «6 + 4»: это почти весь секрет."""
    env_file = tmp_path / ".env"
    env_file.write_text("PANEL_API_TOKEN=shortsec\n", encoding="utf-8")

    result = _run("show", env_file=env_file)

    assert result.returncode == 0, result.stderr
    assert "shortsec" not in result.stdout
    assert "***" in result.stdout


def test_check_masks_secret_values() -> None:
    """`vpsentra-menu check TELEGRAM_BOT_TOKEN <токен>` не должен печатать токен."""
    result = _run("check", "TELEGRAM_BOT_TOKEN", "123456789:AASECRETvalue1234567890")

    assert result.returncode == 0, result.stderr
    assert "AASECRET" not in result.stdout
    assert "скрыто" in result.stdout


def test_interactive_menu_is_framed_and_rejects_bad_choice() -> None:
    """Главное меню — разделы, подменю — настройки, неверный номер ругается."""
    env = dict(os.environ, NO_COLOR="1")
    result = subprocess.run(
        ["bash", str(MENU)],
        input="99\n1\n99\n0\n6\n99\n0\n0\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert "╔" in result.stdout and "╚" in result.stdout
    assert "Диагностика и обслуживание" in result.stdout
    assert "Показать настройки" in result.stdout
    assert "Перезапустить ядро панели" in result.stdout
    assert "Нет такого раздела: 99" in result.stdout
    assert "Нет такого пункта: 99" in result.stdout


def test_menu_has_submenus_for_bot_settings() -> None:
    """Настройки бота разложены по подменю, а не одним плоским списком."""
    text = MENU.read_text(encoding="utf-8")
    names = ("SUB_DIAG", "SUB_TG", "SUB_PANEL", "SUB_LIMITS", "SUB_WEB", "SUB_MAINT")
    for name in names:
        assert f"{name}=(" in text, name
    assert "2) submenu tg" in text
    assert "5) submenu web" in text
    # Новые маршруты алертов доступны из подменю Telegram.
    assert "menu_edit_key ALERT_DIGEST_CHAT_ID" in text
    assert "menu_edit_key ALERT_REPEAT_MINUTES" in text
    # Root-сессия терминала включается из терминала VPS.
    assert "cmd_terminal_root on" in text
    assert "cmd_terminal_root off" in text


def test_menu_lists_every_item_number() -> None:
    """В главном меню и каждом подменю номера идут подряд 0..N."""
    text = MENU.read_text(encoding="utf-8")
    blocks = re.findall(
        r"^(?:MENU_ROWS|SUB_[A-Z]+)=\((.*?)^\)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert not blocks or all(blocks)
    assert len(blocks) >= 6
    for block in blocks:
        rows = re.findall(r'^\s*"(\d+)\|', block, flags=re.MULTILINE)
        numbers = sorted(int(n) for n in rows)
        assert numbers == list(range(len(numbers)))


def test_menu_terminal_command_and_root_validation(tmp_path: Path) -> None:
    """Команда terminal показывает статус терминала, terminal-root требует root."""
    env_file = tmp_path / ".env"
    env_file.write_text("LANGUAGE=ru\n", encoding="utf-8")
    result = _run("terminal", env_file=env_file)
    assert result.returncode == 0, result.stderr
    assert "Терминал" in result.stdout
    if os.geteuid() != 0:
        denied = _run("terminal-root", "on")
        assert denied.returncode != 0
        assert "Нужен root" in denied.stderr


def test_menu_checks_new_alert_routing_values() -> None:
    for key, value in (
        ("ALERT_DIGEST_CHAT_ID", "-1001234567890"),
        ("ALERT_INCIDENT_TOPIC_ID", "42"),
        ("ALERT_REPEAT_MINUTES", "30"),
        ("ALERT_QUIET_START", "23:00"),
        ("ALERT_NOTIFY_RECOVERY", "0"),
    ):
        result = _run("check", key, value)
        assert result.returncode == 0, result.stderr
    for key, value in (
        ("ALERT_DIGEST_CHAT_ID", "chat"),
        ("ALERT_INCIDENT_TOPIC_ID", "-1"),
        ("ALERT_QUIET_START", "25:99"),
        ("ALERT_NOTIFY_RECOVERY", "2"),
    ):
        result = _run("check", key, value)
        assert result.returncode != 0, key


def test_every_editable_key_has_a_plain_description() -> None:
    """Перед вводом значения меню обязано объяснить, что значит ключ."""
    text = MENU.read_text(encoding="utf-8")
    hints = {
        line.strip().split("]", 1)[0][1:]
        for line in text.splitlines()
        if line.lstrip().startswith("[") and ']="' in line
    }
    editable = _run("keys").stdout.split()
    missing = sorted(set(editable) - hints)
    assert not missing, f"у ключей нет описания в KEY_HINT: {missing}"


def test_explain_prints_description_and_current_value(tmp_path: Path) -> None:
    """`explain KEY` — понятное описание настройки и её текущее значение."""
    env_file = tmp_path / ".env"
    env_file.write_text("PANEL_TIMEOUT=15\n", encoding="utf-8")
    result = _run("explain", "PANEL_TIMEOUT", env_file=env_file)
    assert result.returncode == 0, result.stderr
    assert "PANEL_TIMEOUT" in result.stdout
    assert "секунд" in result.stdout.lower()
    assert "15" in result.stdout
    assert "PANEL_TIMEOUT=15" not in result.stdout or "15" in result.stdout

    all_result = _run("explain", env_file=env_file)
    assert all_result.returncode == 0, all_result.stderr
    assert "CPU_WARN" in all_result.stdout
    assert "ALERT_QUIET_START" in all_result.stdout

    denied = _run("explain", "SECRET_OVERRIDE", env_file=env_file)
    assert denied.returncode != 0
    assert "менять нельзя" in denied.stderr


def test_explain_masks_secret_value(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TELEGRAM_BOT_TOKEN=123456789:AAsupersecretvalue\n", encoding="utf-8"
    )
    result = _run("explain", "TELEGRAM_BOT_TOKEN", env_file=env_file)
    assert result.returncode == 0, result.stderr
    assert "AAsupersecretvalue" not in result.stdout
    assert "@BotFather" in result.stdout


def test_menu_version_reads_package_version(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("PANEL_TYPE=s-ui\n", encoding="utf-8")
    env = dict(
        os.environ,
        NO_COLOR="1",
        PREFIX=str(BASE_DIR),
        ENV_FILE=str(env_file),
    )
    result = subprocess.run(
        ["bash", str(MENU), "version"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "VPSentra" in result.stdout
    assert "PANEL_TYPE=s-ui" in result.stdout


def test_interactive_menu_navigates_with_arrow_keys() -> None:
    """В интерактивном терминале меню работает стрелками ↑/↓ и Enter."""
    import pty
    import select
    import time

    env = dict(os.environ, NO_COLOR="1", VPSENTRA_NO_CLEAR="1", TERM="xterm")
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            ["bash", str(MENU)],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            close_fds=True,
        )
        os.close(slave)
        slave = -1

        def drain(seconds: float) -> str:
            out = b""
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.05)
                if ready:
                    try:
                        out += os.read(master, 65536)
                    except OSError:
                        break
            return out.decode("utf-8", "replace")

        output = drain(0.3)
        os.write(master, b"\x1b[B")
        output += drain(0.2)
        os.write(master, b"\r")
        output += drain(0.6)
        os.write(master, b"q")
        drain(0.2)
        os.write(master, b"0")
        drain(0.2)
        assert proc.wait(timeout=3) == 0
    finally:
        if slave >= 0:
            os.close(slave)
        os.close(master)

    assert "↑/↓" in output
    assert "❯" in output
    assert "Telegram и уведомления" in output


def test_gui_shell_exists_and_installed() -> None:
    from vpsentra.settings import BASE_DIR

    gui = BASE_DIR / "install" / "vpsentra-gui"
    assert gui.is_file()
    assert gui.stat().st_mode & 0o111
    text = gui.read_text(encoding="utf-8")
    assert "vpsentra-menu" in text
    assert "127.0.0.1" in text
    install_sh = (BASE_DIR / "install.sh").read_text(encoding="utf-8")
    assert "/usr/local/bin/vpsentra-gui" in install_sh
    menu = (BASE_DIR / "install" / "vpsentra-menu").read_text(encoding="utf-8")
    assert "7|Графическая панель (веб)" in menu
    assert "cmd_gui" in menu
    assert "ESC|" in menu


def test_gui_default_prefix_matches_installer() -> None:
    from vpsentra.settings import BASE_DIR

    gui = (BASE_DIR / "install" / "vpsentra-gui").read_text(encoding="utf-8")
    assert '"/opt/vpsentra"' in gui
    assert "/opt/stacksentry" not in gui


def test_gui_authorization_handles_non_ascii_token() -> None:
    loader = SourceFileLoader(
        "vpsentra_gui_test", str(BASE_DIR / "install" / "vpsentra-gui")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    gui = cast(Any, importlib.util.module_from_spec(spec))
    loader.exec_module(gui)

    class Handler:
        def __init__(self, path: str, headers: dict[str, str]) -> None:
            self.path = path
            self.headers = headers

    assert gui._authorized(Handler("/?token=%C3%A9", {})) is False
    assert gui._authorized(Handler(f"/?token={gui.TOKEN}", {})) is True
    assert gui._content_length(Handler("/", {"Content-Length": "abc"})) == 0
    assert gui._content_length(Handler("/", {"Content-Length": "999999"})) == 65536
