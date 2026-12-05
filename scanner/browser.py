"""Trinh duyet that (Playwright) de mo phong LIVE va bat WebSocket cua TikTok.

Ly do phai dung trinh duyet: TikTok chi cho lay du lieu phong LIVE khi request
duoc ky bang chinh JS cua ho. Mo trang that thi trinh duyet tu ky, ta chi viec
nghe cac goi tin WebSocket no nhan duoc.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from .proto_decode import probe_frame

log = logging.getLogger("ruongxu.browser")

LIVE_DIR = "https://www.tiktok.com/live"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CHROMIUM_PATHS = [
    "/usr/local/bin/chromium",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
]


# --------------------------------------------------------------------------
# Cookie
# --------------------------------------------------------------------------
def parse_cookie_string(raw: str) -> list[dict[str, Any]]:
    """'sessionid=abc; tt-target-idc=useast1a' -> cookies cua Playwright."""
    out = []
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, _, value = part.partition("=")
        out.append(
            {
                "name": name.strip(),
                "value": value.strip(),
                "domain": ".tiktok.com",
                "path": "/",
                "secure": True,
                "sameSite": "Lax",
            }
        )
    return out


def parse_netscape_cookies(text: str) -> list[dict[str, Any]]:
    out = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, path, secure, expires, name, value = parts[:7]
        item = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path or "/",
        }
        if secure.upper() == "TRUE":
            item["secure"] = True
        try:
            exp = int(float(expires))
            if exp > 0:
                item["expires"] = exp
        except Exception:
            pass
        out.append(item)
    return out


def load_cookies(config: dict[str, Any]) -> list[dict[str, Any]]:
    raw = (config.get("cookies") or "").strip()
    if raw:
        if raw.startswith("["):
            try:
                return json.loads(raw)
            except Exception:
                pass
        return parse_cookie_string(raw)

    for path in config.get("cookie_files") or ["cookies.txt", "cookies.json"]:
        if not os.path.exists(path):
            continue
        text = open(path, encoding="utf-8", errors="ignore").read()
        if path.endswith(".json"):
            try:
                data = json.loads(text)
                return data if isinstance(data, list) else data.get("cookies", [])
            except Exception:
                continue
        return parse_netscape_cookies(text)
    return []


# --------------------------------------------------------------------------
# Khoi tao trinh duyet
# --------------------------------------------------------------------------
async def launch_browser(headless: bool = True) -> Browser:
    pw = await async_playwright().start()
    args = [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--mute-audio",
        "--autoplay-policy=no-user-gesture-required",
        "--disable-blink-features=AutomationControlled",
    ]
    errors = []
    for kwargs in (
        {"channel": "chrome"},
        {"channel": "msedge"},
        {},
        {"executable_path": next((p for p in CHROMIUM_PATHS if os.path.exists(p)), "")},
    ):
        try:
            if "executable_path" in kwargs and not kwargs["executable_path"]:
                continue
            browser = await pw.chromium.launch(headless=headless, args=args, **kwargs)
            log.debug("launch ok: %s", kwargs)
            browser._ruongxu_pw = pw  # giu tham chieu de dong
            return browser
        except Exception as exc:  # pragma: no cover
            errors.append(f"{kwargs}: {exc}")
    raise RuntimeError(
        "Khong mo duoc trinh duyet. Hay cai Chrome hoac chay: python -m playwright install chromium\n"
        + "\n".join(errors[:2])
    )


async def close_browser(browser: Browser | None) -> None:
    """Dong browser + giai phong playwright dung cach (tranh warning luc thoat)."""
    if browser is None:
        return
    pw = getattr(browser, "_ruongxu_pw", None)
    try:
        await browser.close()
    except Exception:
        pass
    if pw is not None:
        try:
            await pw.stop()
        except Exception:
            pass


async def new_context(browser: Browser, config: dict[str, Any]) -> BrowserContext:
    ctx = await browser.new_context(
        locale=config.get("locale", "vi-VN"),
        timezone_id=config.get("timezone", "Asia/Ho_Chi_Minh"),
        viewport={"width": 1280, "height": 800},
        user_agent=UA,
    )
    cookies = load_cookies(config)
    if cookies:
        try:
            await ctx.add_cookies(cookies)
            log.info("Da nap %d cookie", len(cookies))
        except Exception as exc:
            log.warning("Nap cookie loi: %s", exc)
    return ctx


# --------------------------------------------------------------------------
# Phat hien cac phong dang LIVE
# --------------------------------------------------------------------------
async def discover_live(context: BrowserContext, config: dict[str, Any]) -> list[str]:
    """Mo trang /live, cuon de load them, gom cac @username dang phat."""
    urls = config.get("discover_urls") or [LIVE_DIR]
    scrolls = int(config.get("discover_scrolls", 6))
    found: list[str] = []
    seen = set()

    page = await context.new_page()
    try:
        for url in urls:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as exc:
                log.warning("Khong mo duoc %s: %s", url, exc)
                continue
            for _ in range(scrolls):
                await page.mouse.wheel(0, 2600)
                await asyncio.sleep(1.2)
            try:
                links = await page.eval_on_selector_all(
                    "a[href*='/live']", "els => els.map(e => e.getAttribute('href'))"
                )
            except Exception:
                links = []
            for href in links or []:
                m = re.match(r"^/@([A-Za-z0-9_.]+)/live", href or "")
                if not m:
                    continue
                user = m.group(1)
                if user.lower() in seen:
                    continue
                seen.add(user.lower())
                found.append(user)
    finally:
        try:
            await page.close()
        except Exception:
            pass
    return found


async def resolve_room_id(context: BrowserContext, username: str) -> tuple[str, bool]:
    """Lay room_id + trang thai live qua API noi bo cua TikTok (khong can ky)."""
    url = (
        "https://www.tiktok.com/api-live/user/room/?aid=1988&appId=1180"
        f"&app_language=vi-VN&app_name=tiktok_web&browser_language=vi-VN"
        f"&browser_name=Mozilla&browser_platform=Win32&browser_version=5.0"
        f"&cookie_enabled=true&device_platform=web_pc&focus_state=true&from_page=user"
        f"&history_len=3&is_fullscreen=false&is_page_visible=true&language=vi&os=windows"
        f"&priority_region=VN&referer=&region=VN&screen_height=1080&screen_width=1920"
        f"&tz_name=Asia%2FHo_Chi_Minh&webcast_language=vi&sourceType=54&uniqueId={username}"
    )
    page = await context.new_page()
    try:
        resp = await page.request.get(url, headers={"Referer": "https://www.tiktok.com/"})
        data = await resp.json()
    except Exception:
        return "", False
    finally:
        try:
            await page.close()
        except Exception:
            pass

    payload = (data or {}).get("data") or {}
    user = payload.get("user") or {}
    room = payload.get("liveRoom") or {}
    is_live = user.get("status") == 2 or room.get("status") == 2 or room.get("status") == 4
    return str(user.get("roomId") or ""), bool(is_live)


# --------------------------------------------------------------------------
# Theo doi 1 phong
# --------------------------------------------------------------------------
@dataclass
class Chest:
    username: str
    link: str
    coins: int
    end_ts: int
    can_open: int
    room_id: str = ""
    chest_id: str = ""
    sender: str = ""
    title: str = ""
    viewers: int = 0

    @property
    def remaining(self) -> int:
        return max(0, self.end_ts - int(time.time())) if self.end_ts else 0

    @property
    def key(self) -> str:
        return f"{self.username}|{self.chest_id}|{self.coins}|{self.end_ts}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "link": self.link,
            "coins": self.coins,
            "remaining_sec": self.remaining,
            "end_ts": self.end_ts,
            "can_open": bool(self.can_open),
            "room_id": self.room_id,
            "chest_id": self.chest_id,
            "sender": self.sender,
            "title": self.title,
            "viewers": self.viewers,
            "found_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }


@dataclass
class RoomWatcher:
    username: str
    context: BrowserContext
    config: dict[str, Any]
    page: Page | None = None
    cdp: Any = None
    chests: list[Chest] = field(default_factory=list)
    frames_seen: int = 0
    webcast_frames: int = 0
    methods: dict[str, int] = field(default_factory=dict)
    login_wall: bool = False
    dom_hints: list[str] = field(default_factory=list)
    started: float = 0.0
    error: str = ""

    @property
    def link(self) -> str:
        return f"https://www.tiktok.com/@{self.username}/live"

    async def open(self) -> bool:
        try:
            self.page = await self.context.new_page()
            self.cdp = await self.context.new_cdp_session(self.page)
            await self.cdp.send("Network.enable")
            self.cdp.on("Network.webSocketFrameReceived", self._on_frame)
            await self.page.goto(self.link, wait_until="domcontentloaded", timeout=45000)
            self.started = time.time()
            return True
        except Exception as exc:
            self.error = str(exc)[:200]
            await self.close()
            return False

    def _on_frame(self, event: dict[str, Any]) -> None:
        try:
            response = event.get("response") or {}
            if response.get("opcode") != 2:
                return
            payload = response.get("payloadData") or ""
            raw = base64.b64decode(payload)
        except Exception:
            return
        self.frames_seen += 1
        try:
            is_webcast, items, methods = probe_frame(raw)
            if is_webcast:
                self.webcast_frames += 1
            for m in methods:
                self.methods[m] = self.methods.get(m, 0) + 1
            for item in items:
                self.chests.append(
                    Chest(
                        username=self.username,
                        link=self.link,
                        coins=int(item.get("coins") or 0),
                        end_ts=int(item.get("end_ts") or 0),
                        can_open=int(item.get("can_open") or 0),
                        room_id=str(item.get("room_id") or ""),
                        chest_id=str(item.get("chest_id") or ""),
                        sender=str(item.get("sender") or ""),
                        title=self.config.get("_title", ""),
                    )
                )
        except Exception:
            pass

    async def refresh_meta(self) -> None:
        """Lay tieu de + so nguoi xem tu DOM (khong bat buoc)."""
        if not self.page:
            return
        try:
            text = await self.page.inner_text("body")
        except Exception:
            return
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        joined = " ".join(lines).lower()
        self.login_wall = any(
            k in joined
            for k in (
                "đăng nhập để tiếp tục xem",
                "log in to continue watching",
                "đăng nhập để xem",
                "login to watch",
            )
        )
        hits = [
            l
            for l in lines
            if ("rương" in l.lower() or "ruong" in l.lower() or "xu" in l.lower())
            and len(l) <= 80
        ]
        self.dom_hints = hits[:12]
        m = re.search(r"([\d.,]+)\s*(?:người xem|viewers|watching)", text, re.I)
        if m:
            try:
                self.config["_viewers"] = int(re.sub(r"[^\d]", "", m.group(1)) or 0)
            except Exception:
                pass

    async def grab_screenshot(self, path: str) -> None:
        if not self.page:
            return
        try:
            await self.page.screenshot(path=path, full_page=False)
        except Exception:
            pass

    async def close(self) -> None:
        if self.page:
            try:
                await self.page.close()
            except Exception:
                pass
            self.page = None
        self.cdp = None
