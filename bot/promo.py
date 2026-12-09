"""Promo posts: the admin's text with link buttons under it.

The admin sends "/promo", the post text, and at the end lines like
"Перейти на канал - https://t.me/..." (several buttons in one row are split with " | ").
Bold, italics and links typed in Telegram are kept.
"""
from __future__ import annotations

import re
from typing import Optional

BUTTON = re.compile(r"^\s*(.+?)\s+[-–—]\s+((?:https?://|tg://|t\.me/)\S+)\s*$")

HELP = (
    "Як зробити рекламний пост з кнопками:\n"
    "/promo\n"
    "Текст поста (жирний, курсив і посилання збережуться)\n"
    "Перейти на канал - https://t.me/madmans_esprit_news\n"
    "Послухати - https://youtube.com/... | Instagram - https://instagram.com/...\n\n"
    "Кожен рядок з посиланням у кінці – ряд кнопок, \" | \" ставить кілька кнопок поруч. "
    "Можна надіслати фото з таким підписом."
)


def utf16(text: str) -> int:
    """Telegram counts entity offsets in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def parse_row(line: str) -> Optional[list[dict]]:
    row = []
    for part in line.split(" | "):
        match = BUTTON.match(part)
        if not match:
            return None
        url = match.group(2)
        row.append({"text": match.group(1), "url": url if "://" in url else "https://" + url})
    return row


def parse(text: str, entities: Optional[list[dict]] = None) -> Optional[tuple[str, list[dict], dict]]:
    """(post text, its entities, inline keyboard), or None when there's no text or no buttons."""
    command = re.match(r"\s*/\S+\s*", text)
    start = command.end() if command else 0
    lines = text[start:].rstrip().split("\n")
    rows = []
    while lines and (row := parse_row(lines[-1])):
        rows.insert(0, row)
        lines.pop()
    body = "\n".join(lines).rstrip()
    if not body or not rows:
        return None
    first, last = utf16(text[:start]), utf16(text[:start]) + utf16(body)
    kept = []
    for entity in entities or []:
        if entity["type"] == "bot_command" or entity["offset"] < first:
            continue
        end = min(entity["offset"] + entity["length"], last)
        if end > entity["offset"]:
            kept.append({**entity, "offset": entity["offset"] - first, "length": end - entity["offset"]})
    return body, kept, {"inline_keyboard": rows}
