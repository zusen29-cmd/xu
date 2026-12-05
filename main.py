#!/usr/bin/env python3
"""TikTok Ruong Xu Scanner.

Quet cac phong TikTok LIVE dang phat va bao khi trong phong xuat hien RƯƠNG XU:
  - so Xu trong ruong
  - thoi gian con lai
  - link phong de ban tu vao mo

Cach dung nhanh:
    python run.py                 # quet tu dong tren trang /live
    python run.py --targets a,b   # chi theo doi vai nick
    python run.py --check @nick   # xem thu 1 phong, in ra nhung gi tim duoc
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from typing import Any

from scanner.browser import (
    RoomWatcher,
    close_browser,
    discover_live,
    launch_browser,
    new_context,
)
from scanner.notify import (
    BOLD,
    CYAN,
    GREEN,
    GREY,
    RESET,
    format_chest,
    telegram_send,
    telegram_text,
)
from scanner.store import ChestStore

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG: dict[str, Any] = {
    "targets": [],                  # nick thu cong, vd: ["shopee_vn", "kfc_vietnam"]
    "discover_urls": ["https://www.tiktok.com/live"],
    "discover_scrolls": 6,
    "max_rooms": 3,                 # so phong mo cung luc
    "room_ttl": 120,                # giay theo doi 1 phong roi doi phong khac
    "rediscover_every": 300,        # giay lam moi danh sach phong live
    "headless": True,
    "min_coins": 0,                 # bo qua ruong duoi X xu
    "only_openable": False,
    "beep": True,
    "output_dir": "output",
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "cookies": "",
    "cookie_files": ["cookies.txt", "cookies.json"],
    "locale": "vi-VN",
    "timezone": "Asia/Ho_Chi_Minh",
}


def load_config(path: str) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    for candidate in (path, os.path.join(BASE_DIR, "config.json")):
        if candidate and os.path.exists(candidate):
            try:
                with open(candidate, encoding="utf-8") as fh:
                    cfg.update(json.load(fh))
                print(f"{GREY}• cấu hình: {candidate}{RESET}")
            except Exception as exc:
                print(f"! Không đọc được {candidate}: {exc}")
            break
    return cfg


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Quét rương Xu trên TikTok LIVE")
    p.add_argument("-c", "--config", default=os.path.join(BASE_DIR, "config.json"))
    p.add_argument("-t", "--targets", default="", help="danh sách nick, cách nhau dấu phẩy")
    p.add_argument("--check", default="", help="chỉ kiểm tra 1 phòng (@nick hoặc link) rồi thoát")
    p.add_argument("--once", action="store_true", help="quét 1 vòng rồi thoát")
    p.add_argument("--max-rooms", type=int, default=0, help="số phòng mở cùng lúc")
    p.add_argument("--ttl", type=int, default=0, help="giây theo dõi mỗi phòng")
    p.add_argument("--duration", type=int, default=0, help="tổng thời gian chạy (giây), 0 = vô hạn")
    p.add_argument("--min-coins", type=int, default=-1, help="chỉ báo rương có ít nhất X xu")
    p.add_argument("--openable", action="store_true", help="chỉ báo rương đã mở được")
    p.add_argument("--headed", action="store_true", help="hiện cửa sổ trình duyệt")
    p.add_argument("--no-discover", action="store_true", help="không quét trang /live, chỉ dùng --targets")
    p.add_argument("--selftest", action="store_true", help="tự kiểm tra bộ giải mã rương (không cần mạng)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args()


def normalize_target(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if "tiktok.com" in value:
        part = value.split("tiktok.com", 1)[1]
        part = part.strip("/")
        if part.startswith("@"):
            part = part[1:]
        return part.split("/")[0].lstrip("@")
    return value.lstrip("@")


def beep() -> None:
    try:
        if os.name == "nt":
            import winsound

            winsound.Beep(880, 160)
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()
    except Exception:
        pass


class Scanner:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.store = ChestStore(os.path.join(BASE_DIR, cfg.get("output_dir", "output"), "chests.jsonl"))
        self.watchers: dict[str, RoomWatcher] = {}
        self.queue: list[str] = []
        self.candidates: list[str] = []
        self.last_discover = 0.0
        self.reported = 0

    # ---------------------------------------------------------------- report
    async def report(self, chest) -> None:
        if chest.coins < max(0, int(self.cfg.get("min_coins") or 0)):
            return
        if self.cfg.get("only_openable") and not chest.can_open:
            return
        if chest.end_ts and chest.remaining <= 0 and not chest.can_open:
            return
        if not self.store.add(chest):
            return
        self.reported += 1
        print(format_chest(chest.to_dict()), flush=True)
        if self.cfg.get("beep"):
            beep()
        if self.cfg.get("telegram_bot_token") and self.cfg.get("telegram_chat_id"):
            asyncio.create_task(telegram_send(self.cfg, telegram_text(chest.to_dict())))

    # ------------------------------------------------------------- discovery
    async def refresh_candidates(self, context) -> None:
        now = time.time()
        manual = [normalize_target(t) for t in (self.cfg.get("targets") or [])]
        candidates = [t for t in manual if t]

        if not self.cfg.get("_no_discover"):
            print(f"{GREY}• đang lấy danh sách phòng LIVE...{RESET}", flush=True)
            found = await discover_live(context, self.cfg)
            print(f"{GREY}• tìm thấy {len(found)} phòng đang LIVE{RESET}", flush=True)
            for user in found:
                if user not in candidates:
                    candidates.append(user)

        self.candidates = candidates
        self.queue = [c for c in candidates if c not in self.watchers]
        self.last_discover = now

    # ------------------------------------------------------------------ loop
    async def tick(self, context) -> None:
        # don watcher het han
        now = time.time()
        for user in list(self.watchers):
            w = self.watchers[user]
            for chest in w.chests:
                await self.report(chest)
            w.chests.clear()
            if now - w.started > float(self.cfg.get("room_ttl") or 120):
                await w.close()
                self.watchers.pop(user, None)
                self.queue.append(user)

        # mo them phong
        max_rooms = max(1, int(self.cfg.get("max_rooms") or 3))
        while len(self.watchers) < max_rooms and self.queue:
            user = self.queue.pop(0)
            watcher = RoomWatcher(username=user, context=context, config=self.cfg)
            ok = await watcher.open()
            if not ok:
                print(f"{GREY}• bỏ qua @{user}: {watcher.error}{RESET}", flush=True)
                continue
            self.watchers[user] = watcher
            print(f"{GREY}• đang theo dõi @{user}{RESET}", flush=True)

        # cap nhat tieu de / goi y trong DOM
        for w in self.watchers.values():
            try:
                await w.refresh_meta()
            except Exception:
                pass

    async def run(self, duration: int = 0) -> None:
        browser = await launch_browser(headless=not self.cfg.get("_headed"))
        context = await new_context(browser, self.cfg)
        started = time.time()
        try:
            await self.refresh_candidates(context)
            if self.cfg.get("_once") and not duration:
                duration = int(self.cfg.get("room_ttl") or 120) + 10
            while True:
                await self.tick(context)
                if duration and time.time() - started > duration:
                    break
                if time.time() - self.last_discover > float(self.cfg.get("rediscover_every") or 300):
                    await self.refresh_candidates(context)
                await asyncio.sleep(2)
        except KeyboardInterrupt:
            print("\nDừng theo yêu cầu.")
        finally:
            for w in list(self.watchers.values()):
                for chest in w.chests:
                    await self.report(chest)
                await w.close()
            await context.close()
            await close_browser(browser)

        out_dir = os.path.join(BASE_DIR, self.cfg.get("output_dir", "output"))
        os.makedirs(out_dir, exist_ok=True)
        report_path = os.path.join(out_dir, "ket_qua.json")
        self.store.save_report(report_path)
        print(f"\n{GREEN}Xong.{RESET} Bắt được {BOLD}{self.reported}{RESET} rương.")
        print(f"{GREY}• lưu tại: {report_path}{RESET}")


async def check_one(cfg: dict[str, Any], target: str, seconds: int = 30) -> None:
    user = normalize_target(target)
    browser = await launch_browser(headless=not cfg.get("_headed"))
    context = await new_context(browser, cfg)
    watcher = RoomWatcher(username=user, context=context, config=cfg)
    print(f"{CYAN}Mở phòng: https://www.tiktok.com/@{user}/live{RESET}")
    ok = await watcher.open()
    if not ok:
        print(f"! Không mở được: {watcher.error}")
        await context.close()
        await close_browser(browser)
        return
    try:
        for i in range(seconds):
            await asyncio.sleep(1)
            if watcher.chests:
                for chest in watcher.chests:
                    print(format_chest(chest.to_dict()))
                watcher.chests.clear()
        await watcher.refresh_meta()
        print(f"\n• frame WebSocket nhận được: {watcher.frames_seen} (webcast: {watcher.webcast_frames})")
        if watcher.methods:
            top = sorted(watcher.methods.items(), key=lambda kv: -kv[1])[:12]
            print("• loại tin nhắn bắt được: " + ", ".join(f"{k}×{v}" for k, v in top))
        print(f"• đăng nhập: {'CHƯA (TikTok chặn xem sau ~20 giây)' if watcher.login_wall else 'ổn'}")
        print(f"• rương phát hiện: {len(watcher.chests)}")
        if watcher.dom_hints:
            print("• chữ trên trang có liên quan 'rương/xu':")
            for line in watcher.dom_hints:
                print(f"    – {line}")
        shots = os.path.join(BASE_DIR, cfg.get("output_dir", "output"))
        os.makedirs(shots, exist_ok=True)
        shot_path = os.path.join(shots, f"check_{user}.png")
        await watcher.grab_screenshot(shot_path)
        print(f"• ảnh chụp phòng: {shot_path}")
    finally:
        await watcher.close()
        await context.close()
        await close_browser(browser)


def selftest() -> int:
    """Dung 1 goi tin gia lap giong het dinh dang TikTok gui -> kiem tra giai ma."""
    import base64
    import gzip

    from TikTokLive.proto import (
        ProtoMessageFetchResult,
        PushHeader,
        WebcastPushFrame,
    )
    from TikTokLive.proto import ProtoMessageFetchResultBaseProtoMessage as Base
    from TikTokLiveProto.v1 import TreasureBoxData
    from TikTokLiveProto.v1 import WebcastEnvelopeMessage as EnvV1
    from TikTokLiveProto.v2 import WebcastEnvelopeMessage as EnvV2
    from TikTokLiveProto.v2 import WebcastEnvelopeMessageEnvelopeInfo as InfoV2

    from scanner.proto_decode import probe_frame

    now = int(time.time())
    cases = [
        ("v1 (rương Xu)", bytes(EnvV1(treasure_box_data=TreasureBoxData(
            coins=2500, can_open=0, timestamp=(now + 90) * 1000)))),
        ("v2 (lucky bag)", bytes(EnvV2(envelope_info=InfoV2(
            diamond_count=1500, unpack_at=now + 45, room_id="123", envelope_id="abc")))),
    ]
    ok = True
    for name, payload in cases:
        result = ProtoMessageFetchResult(messages=[
            Base(method="WebcastEnvelopeMessage", msg_id=1, payload=payload)
        ])
        frame = bytes(WebcastPushFrame(
            seq_id=1,
            log_id=1,
            payload=gzip.compress(bytes(result)),
            headers=[PushHeader(key="compress_type", value="gzip")],
        ))
        b64 = base64.b64encode(frame).decode()
        is_webcast, chests, methods = probe_frame(base64.b64decode(b64))
        if chests:
            c = chests[0]
            print(f"{GREEN}✔ {name}{RESET}: {c['coins']} Xu, còn {c['end_ts'] - now}s")
        else:
            ok = False
            print(f"✘ {name}: không giải mã được")
    print("\n" + ("Bộ giải mã OK." if ok else "Bộ giải mã có vấn đề."))
    return 0 if ok else 1


def main() -> None:
    args = parse_args()
    cfg = load_config(args.config)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if args.targets:
        cfg["targets"] = [t for t in args.targets.split(",") if t.strip()]
    if args.max_rooms:
        cfg["max_rooms"] = args.max_rooms
    if args.ttl:
        cfg["room_ttl"] = args.ttl
    if args.min_coins >= 0:
        cfg["min_coins"] = args.min_coins
    if args.openable:
        cfg["only_openable"] = True
    cfg["_headed"] = args.headed
    cfg["_once"] = args.once
    cfg["_no_discover"] = args.no_discover

    if args.selftest:
        sys.exit(selftest())

    if args.check:
        asyncio.run(check_one(cfg, args.check))
        return

    if not cfg.get("targets") and args.no_discover:
        print("Chưa có nick nào để theo dõi. Thêm vào config.json mục \"targets\" hoặc dùng --targets.")
        return

    try:
        asyncio.run(Scanner(cfg).run(duration=args.duration))
    except RuntimeError as exc:
        print(f"\n! {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
