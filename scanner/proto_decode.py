"""Giai ma frame WebSocket cua phong LIVE TikTok -> tim su kien RƯƠNG XU.

TikTok day du lieu qua WebSocket dang protobuf:
    WebcastPushFrame -> (gzip) -> ProtoMessageFetchResult -> [message {method, payload}]

Ruong xu nam trong message co method "WebcastEnvelopeMessage".
Co 2 schema khac nhau tuy phien ban app/web, nen ta thu lan luot ca hai.
"""

from __future__ import annotations

import base64
import gzip
import logging
import time
from typing import Any, Iterable

from TikTokLive.client.ws.ws_utils import (
    extract_webcast_push_frame,
    extract_webcast_response_message,
)

try:  # schema moi (v2): envelope_info.diamond_count + unpack_at
    from TikTokLiveProto.v2 import WebcastEnvelopeMessage as EnvelopeV2
except Exception:  # pragma: no cover
    EnvelopeV2 = None

try:  # schema cu (v1): treasure_box_data.coins + timestamp
    from TikTokLiveProto.v1 import WebcastEnvelopeMessage as EnvelopeV1
except Exception:  # pragma: no cover
    EnvelopeV1 = None

log = logging.getLogger("ruongxu.decode")

# TikTok doi ten message theo thoi gian -> nhan dien theo tu khoa cho ben
CHEST_KEYWORDS = ("envelope", "treasure", "lucky", "chest", "giftbox", "redpacket")


def is_chest_method(method: str) -> bool:
    low = (method or "").lower()
    return any(k in low for k in CHEST_KEYWORDS)


def _norm_ts(value: int) -> int:
    """Chuan hoa timestamp ve giay (TikTok luc thi giay, luc thi mili-giay)."""
    if not value:
        return 0
    return value // 1000 if value > 10_000_000_000 else int(value)


def _parse_v2(payload: bytes) -> dict[str, Any] | None:
    if EnvelopeV2 is None:
        return None
    try:
        msg = EnvelopeV2().parse(payload)
    except Exception:
        return None
    info = getattr(msg, "envelope_info", None)
    if info is None:
        return None
    coins = int(getattr(info, "diamond_count", 0) or 0)
    end_ts = _norm_ts(int(getattr(info, "unpack_at", 0) or 0))
    if coins <= 0 and end_ts <= 0:
        return None
    return {
        "coins": coins,
        "end_ts": end_ts,
        "can_open": 1 if end_ts and end_ts <= time.time() else 0,
        "room_id": str(getattr(info, "room_id", "") or ""),
        "chest_id": str(getattr(info, "envelope_id", "") or ""),
        "sender": str(getattr(info, "send_user_name", "") or ""),
        "schema": "v2",
    }


def _parse_v1(payload: bytes) -> dict[str, Any] | None:
    if EnvelopeV1 is None:
        return None
    try:
        msg = EnvelopeV1().parse(payload)
    except Exception:
        return None
    data = getattr(msg, "treasure_box_data", None)
    if data is None:
        return None
    coins = int(getattr(data, "coins", 0) or 0)
    end_ts = _norm_ts(int(getattr(data, "timestamp", 0) or 0))
    if coins <= 0 and end_ts <= 0:
        return None
    return {
        "coins": coins,
        "end_ts": end_ts,
        "can_open": int(getattr(data, "can_open", 0) or 0),
        "room_id": "",
        "chest_id": "",
        "sender": "",
        "schema": "v1",
    }


def _plausible_ts(ts: int) -> bool:
    if not ts:
        return True
    now = int(time.time())
    return now - 7200 <= ts <= now + 172800


def _score(item: dict[str, Any]) -> int:
    """Cham diem ban ghi: protobuf doc sai schema van ra so rac, phai loc."""
    score = 0
    if _plausible_ts(item["end_ts"]):
        score += 4
    if item["coins"] > 0:
        score += 2
    if item.get("chest_id"):
        score += 1
    if item.get("room_id"):
        score += 1
    return score


def decode_chest_payload(payload: bytes) -> dict[str, Any] | None:
    """Thu ca 2 schema (TikTok doi schema theo thoi gian), chon ban hop ly nhat."""
    candidates = [c for c in (_parse_v1(payload), _parse_v2(payload)) if c]
    if not candidates:
        return None
    return max(candidates, key=_score)


def frame_bytes(payload_data: str) -> bytes | None:
    """CDP tra ve payload base64 voi frame nhi phan."""
    try:
        return base64.b64decode(payload_data, validate=False)
    except Exception:
        try:
            return payload_data.encode("latin-1", "ignore")
        except Exception:
            return None


def decode_frame(raw: bytes) -> list[dict[str, Any]]:
    """1 frame WebSocket -> danh sach ruong tim duoc."""
    return probe_frame(raw)[1]


def probe_frame(raw: bytes) -> tuple[bool, list[dict[str, Any]], list[str]]:
    """Tra ve (co phai goi webcast, danh sach ruong, danh sach ten message)."""
    if not raw:
        return False, [], []
    # Mot so frame cua TikTok bi boc them 4 byte header / hoac la gzip tran
    candidates: list[bytes] = [raw]
    if raw[:2] == b"\x1f\x8b":
        try:
            candidates.append(gzip.decompress(raw))
        except Exception:
            pass

    out: list[dict[str, Any]] = []
    methods: list[str] = []
    is_webcast = False
    for data in candidates:
        try:
            push = extract_webcast_push_frame(data)
        except Exception:
            continue
        if not getattr(push, "payload", None):
            continue
        try:
            result = extract_webcast_response_message(push)
        except Exception:
            continue
        messages = getattr(result, "messages", []) or []
        if messages:
            is_webcast = True
        for msg in messages:
            method = getattr(msg, "method", "") or ""
            if method:
                methods.append(method)
            if not is_chest_method(method):
                continue
            payload = getattr(msg, "payload", b"") or b""
            if not payload:
                continue
            chest = decode_chest_payload(payload)
            if chest:
                chest["method"] = method
                chest["seen_at"] = int(time.time())
                out.append(chest)
        if out:
            break
    return is_webcast, out, methods


def decode_frames(payloads: Iterable[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for p in payloads:
        raw = frame_bytes(p)
        if not raw:
            continue
        items.extend(decode_frame(raw))
    return items
