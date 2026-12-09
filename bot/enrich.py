"""Small additions to every post: member hashtags and Korean times shown in Kyiv time.

Hashtags: each account in config.yaml may have a `tag`. A post gets the tag of the
account it came from, plus the tags of every account its text mentions (by name,
handle or one of its `aliases`). Accounts with `only_mentions: true` (e.g. the
management) are published only when they mention someone with a tag.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

SEOUL = ZoneInfo("Asia/Seoul")
KYIV = ZoneInfo("Europe/Kyiv")


def _aliases(account: dict) -> list[str]:
    names = [account.get("name"), account.get("tag"), account.get("x"), account.get("instagram")]
    names += account.get("aliases") or []
    return [n for n in names if n]


def _mentions(text: str, alias: str) -> bool:
    # Whole words only, so "Geon" doesn't match inside "Geonwoo"; "@" and "#" are allowed before.
    return re.search(rf"(?<![\w]){re.escape(alias)}(?!\w)", text, re.IGNORECASE) is not None


def tags_for(cfg: dict, text: str, author: str = "") -> list[str]:
    tagged = [a for a in cfg.get("accounts", []) if a.get("tag")]
    found = []
    for account in tagged:
        if account["name"] == author or any(_mentions(text, alias) for alias in _aliases(account)):
            if account["tag"] not in found:
                found.append(account["tag"])
    return found


def mentions_anyone(cfg: dict, text: str, author: str) -> bool:
    """For only_mentions accounts: does the post mention any tagged account but the author?"""
    others = [a for a in cfg.get("accounts", []) if a.get("tag") and a["name"] != author]
    return any(_mentions(text, alias) for a in others for alias in _aliases(a))


# "8PM KST", "8 p.m. KST", "20:00 KST", "8:30 PM (KST)", "20시 KST" is not handled: Korean text
# is translated anyway, and the translation usually spells the time out in English.
KST_TIME = re.compile(
    r"(?<![\d:])(\d{1,2})(?::(\d{2}))?\s*([AaPp]\.?\s?[Mm]\.?)?\s*(?:\(\s*KST\s*\)|KST\b)"
    r"(?!\s*\(\d{2}:\d{2} за Києвом)"  # already converted
)


def kyiv_time(text: str, when: Optional[datetime] = None) -> str:
    """Appends the Kyiv time after every Korean time: "8PM KST (14:00 за Києвом)"."""
    if not text or "KST" not in text:
        return text
    day = (when or datetime.now(SEOUL)).astimezone(SEOUL).date()

    def convert(match: re.Match) -> str:
        hour, minute = int(match.group(1)), int(match.group(2) or 0)
        meridiem = (match.group(3) or "").lower().replace(".", "").replace(" ", "")
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        if hour > 23 or minute > 59:
            return match.group(0)
        seoul = datetime(day.year, day.month, day.day, hour, minute, tzinfo=SEOUL)
        kyiv = seoul.astimezone(KYIV)
        note = ", напередодні" if kyiv.date() < seoul.date() else ""
        return f"{match.group(0)} ({kyiv:%H:%M} за Києвом{note})"

    return KST_TIME.sub(convert, text)
