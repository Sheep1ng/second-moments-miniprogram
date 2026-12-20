from __future__ import annotations

import argparse
import json
import random
import re
import time
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any

import httpx

PROJECT_DIR = Path(__file__).resolve().parents[2]
OUTPUT_PATH = (
    PROJECT_DIR
    / "backend"
    / "app"
    / "ai"
    / "bilibili_nickname_pool.json"
)

RANKING_URL = "https://api.bilibili.com/x/web-interface/ranking/v2"
COMMENTS_URL = "https://api.bilibili.com/x/v2/reply"
DEFAULT_RIDS = (
    0,
    1,
    3,
    4,
    5,
    36,
    138,
    160,
    181,
    211,
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Accept": "application/json,text/plain,*/*",
}

_ALLOWED_NAME_RE = re.compile(r"^[\w\u4e00-\u9fff ·\-]{1,16}$")
_REPEATED_CHAR_RE = re.compile(r"(.)\1{5,}")
_DENY_SUBSTRINGS = (
    "official",
    "bilibili",
    "哔哩哔哩",
    "官方",
    "客服",
    "管理员",
    "公告",
    "旗舰店",
    "抽奖",
    "加群",
    "微信",
    "公众号",
    "qq群",
    "代购",
    "广告",
    "优惠",
    "秒杀",
    "色情",
    "约炮",
    "博彩",
    "赌场",
)
_RESERVED_NAMES = {"阿栀", "老周", "小满", "闻溪", "七喜", "南星"}


def normalize_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name).strip().casefold()


def clean_public_name(raw_name: object) -> str | None:
    if not isinstance(raw_name, str):
        return None
    name = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", raw_name)).strip()
    if not 1 <= len(name) <= 16:
        return None
    if name in _RESERVED_NAMES:
        return None
    if _ALLOWED_NAME_RE.fullmatch(name) is None:
        return None
    if name[0] in {"·", "-"} or name[-1] in {"·", "-", " "}:
        return None
    # The project deliberately avoids numeric suffixes and numbered handles.
    if any(char.isdigit() for char in name):
        return None
    lowered = name.casefold()
    if any(part in lowered for part in _DENY_SUBSTRINGS):
        return None
    if _REPEATED_CHAR_RE.search(name) is not None:
        return None
    return name


def _get_json(
    client: httpx.Client,
    url: str,
    params: dict[str, Any],
    *,
    pause_seconds: float,
) -> dict[str, Any] | None:
    for attempt in range(2):
        try:
            response = client.get(url, params=params)
        except httpx.HTTPError:
            response = None
        if response is not None and response.status_code == 200:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                if payload.get("code") == 0:
                    if pause_seconds > 0:
                        time.sleep(pause_seconds)
                    return payload
                if payload.get("code") in {-412, -352}:
                    return None
        if response is not None and response.status_code in {412, 429}:
            return None
        if attempt == 0 and pause_seconds > 0:
            time.sleep(max(0.5, pause_seconds * 2))
    if pause_seconds > 0:
        time.sleep(pause_seconds)
    return None


def collect_video_aids(
    client: httpx.Client,
    *,
    rids: tuple[int, ...],
    videos_per_category: int,
    max_total_videos: int,
    start_offset: int,
    pause_seconds: float,
) -> list[int]:
    aids: list[int] = []
    seen: set[int] = set()
    for rid in rids:
        if len(aids) >= max_total_videos:
            break
        payload = _get_json(
            client,
            RANKING_URL,
            {"rid": rid, "type": "all"},
            pause_seconds=pause_seconds,
        )
        if payload is None:
            continue
        entries = (payload.get("data") or {}).get("list") or []
        if start_offset > 0:
            entries = entries[start_offset:]
        added = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            aid = entry.get("aid")
            if not isinstance(aid, int) or aid <= 0 or aid in seen:
                continue
            seen.add(aid)
            aids.append(aid)
            added += 1
            if added >= videos_per_category or len(aids) >= max_total_videos:
                break
    return aids


def _walk_replies(
    replies: object,
    *,
    names: set[str],
    seen_normalized: set[str],
) -> None:
    if not isinstance(replies, list):
        return
    for reply in replies:
        if not isinstance(reply, dict):
            continue
        member = reply.get("member")
        if isinstance(member, dict):
            level_info = member.get("level_info")
            level = (
                level_info.get("current_level")
                if isinstance(level_info, dict)
                else 0
            )
            if isinstance(level, int) and level >= 4:
                name = clean_public_name(member.get("uname"))
                if name is not None:
                    normalized = normalize_name(name)
                    if normalized not in seen_normalized:
                        seen_normalized.add(normalized)
                        names.add(name)
        _walk_replies(
            reply.get("replies"),
            names=names,
            seen_normalized=seen_normalized,
        )


def collect_comment_names(
    client: httpx.Client,
    aids: list[int],
    *,
    comment_pages: int,
    pause_seconds: float,
    initial_names: set[str] | None = None,
    target_count: int | None = None,
    on_progress: Any = None,
) -> set[str]:
    names = set(initial_names or ())
    seen_normalized = {normalize_name(name) for name in names}
    for index, aid in enumerate(aids, start=1):
        if target_count is not None and len(names) >= target_count:
            break
        for page in range(1, comment_pages + 1):
            if target_count is not None and len(names) >= target_count:
                break
            payload = _get_json(
                client,
                COMMENTS_URL,
                {
                    "type": 1,
                    "oid": aid,
                    "pn": page,
                    "ps": 20,
                    "sort": 2,
                },
                pause_seconds=pause_seconds,
            )
            if payload is None:
                return names
            data = payload.get("data") or {}
            _walk_replies(
                data.get("replies"),
                names=names,
                seen_normalized=seen_normalized,
            )
        if on_progress is not None and index % 5 == 0:
            on_progress(names)
    return names


def load_existing_names() -> set[str]:
    if not OUTPUT_PATH.is_file():
        return set()
    try:
        payload = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    raw_names = payload.get("names") if isinstance(payload, dict) else None
    if not isinstance(raw_names, list):
        return set()
    names: set[str] = set()
    for item in raw_names:
        cleaned = clean_public_name(item)
        if cleaned is not None:
            names.add(cleaned)
    return names


def write_pool(names: set[str], *, seed: int) -> None:
    ordered = sorted(names)
    random.Random(seed).shuffle(ordered)
    payload = {
        "source": "Bilibili public ranking and comment APIs",
        "scope": "Public display names from comments by LV4+ accounts",
        "collected_at": date.today().isoformat(),
        "minimum_level": 4,
        "name_count": len(ordered),
        "names": ordered,
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Collect public LV4+ Bilibili display names into a local pool."
    )
    parser.add_argument(
        "--videos-per-category",
        type=int,
        default=6,
    )
    parser.add_argument("--comment-pages", type=int, default=1)
    parser.add_argument("--max-total-videos", type=int, default=60)
    parser.add_argument("--start-offset", type=int, default=0)
    parser.add_argument("--target-count", type=int, default=2000)
    parser.add_argument("--pause", type=float, default=0.25)
    parser.add_argument("--cooldown-after-ranking", type=float, default=15.0)
    parser.add_argument("--seed", type=int, default=20261220)
    args = parser.parse_args()

    existing_names = load_existing_names()
    print(f"Existing pool: {len(existing_names)} names.")
    if args.target_count > 0 and len(existing_names) >= args.target_count:
        print("Nickname pool already meets target count.")
        return

    timeout = httpx.Timeout(12.0, connect=8.0)
    with httpx.Client(
        headers=HEADERS,
        timeout=timeout,
        follow_redirects=True,
    ) as client:
        aids = collect_video_aids(
            client,
            rids=DEFAULT_RIDS,
            videos_per_category=max(1, args.videos_per_category),
            max_total_videos=max(1, args.max_total_videos),
            start_offset=max(0, args.start_offset),
            pause_seconds=max(0.0, args.pause),
        )
        print(f"Collected {len(aids)} public videos for comments.")
        if args.cooldown_after_ranking > 0:
            time.sleep(args.cooldown_after_ranking)
        names = collect_comment_names(
            client,
            aids,
            comment_pages=max(1, args.comment_pages),
            pause_seconds=max(0.0, args.pause),
            initial_names=existing_names,
            target_count=args.target_count if args.target_count > 0 else None,
            on_progress=lambda current: write_pool(
                current,
                seed=args.seed,
            ),
        )

    write_pool(names, seed=args.seed)
    print(f"Wrote {len(names)} names to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
