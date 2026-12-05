"""In ra man hinh + day thong bao (Telegram neu co cau hinh)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request
from typing import Any

log = logging.getLogger("ruongxu.notify")

RESET = "\033[0m"
BOLD = "\033[1m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
GREY = "\033[90m"


def fmt_money(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def fmt_time(seconds: int) -> str:
    seconds = max(0, int(seconds))
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_chest(chest: dict[str, Any], color: bool = True) -> str:
    ts = time.strftime("%H:%M:%S")
    remain = int(chest.get("remaining_sec") or 0)
    coins = int(chest.get("coins") or 0)
    user = chest.get("username", "")
    link = chest.get("link", "")
    if not chest.get("end_ts"):
        state = "chưa rõ thời gian"
    elif chest.get("can_open"):
        state = "MỞ ĐƯỢC NGAY"
    else:
        state = f"còn {fmt_time(remain)}"

    if color:
        head = f"{GREY}[{ts}]{RESET} {BOLD}@{user}{RESET}"
        coin = f"{GREEN}{fmt_money(coins)} Xu{RESET}"
        tail = f"{YELLOW}{state}{RESET}"
        return f"{head}  {coin}  {tail}\n{'':14}{CYAN}{link}{RESET}"
    return f"[{ts}] @{user}  {fmt_money(coins)} Xu  {state}\n            {link}"


async def telegram_send(config: dict[str, Any], text: str) -> bool:
    token = (config.get("telegram_bot_token") or "").strip()
    chat_id = str(config.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps(
        {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": False,
        }
    ).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        loop = asyncio.get_running_loop()
        def _send():
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status == 200
        ok = await loop.run_in_executor(None, _send)
        if not ok:
            log.warning("Telegram: gửi thất bại (status không phải 200)")
        return ok
    except Exception as exc:
        log.warning("Telegram: lỗi gửi tin — %s", exc)
        return False


def telegram_text(chest: dict[str, Any]) -> str:
    remain = int(chest.get("remaining_sec") or 0)
    if not chest.get("end_ts"):
        state = "chưa rõ thời gian"
    elif chest.get("can_open"):
        state = "mở được ngay"
    else:
        state = f"còn {fmt_time(remain)}"
    return (
        f"🎁 RƯƠNG XU — @{chest.get('username')}\n"
        f"💰 {fmt_money(int(chest.get('coins') or 0))} Xu\n"
        f"⏳ {state}\n"
        f"🔗 {chest.get('link')}"
    )
