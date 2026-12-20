"""Telegram message formatting (entities) to the HTML that the Bot API accepts back.

Entity offsets count UTF-16 code units, so the text is cut in that encoding.
"""

from __future__ import annotations

import re
from html import escape, unescape

TAGS = {
    "bold": "b", "italic": "i", "underline": "u", "strikethrough": "s", "spoiler": "tg-spoiler",
    "code": "code", "pre": "pre", "blockquote": "blockquote", "expandable_blockquote": "blockquote expandable",
}


def _open_close(entity: dict) -> tuple[str, str] | None:
    kind = entity.get("type")
    if kind == "text_link":
        return f'<a href="{escape(entity["url"])}">', "</a>"
    if kind in TAGS:
        tag = TAGS[kind]
        return f"<{tag}>", f"</{tag.split()[0]}>"
    return None  # plain links, mentions, hashtags, commands: Telegram shows them by itself


def to_html(text: str, entities: list[dict] | None) -> str:
    units = text.encode("utf-16-le")
    events = []
    for entity in entities or []:
        tags = _open_close(entity)
        if not tags:
            continue
        start, end = entity["offset"], entity["offset"] + entity["length"]
        # Closing tags come before opening ones at the same spot; inner entities close first.
        events.append((start, 1, -end, tags[0]))
        events.append((end, 0, -start, tags[1]))
    events.sort()
    out, position = [], 0
    for at, _, _, tag in events:
        out.append(escape(units[position * 2 : at * 2].decode("utf-16-le"), quote=False))
        out.append(tag)
        position = at
    out.append(escape(units[position * 2 :].decode("utf-16-le"), quote=False))
    return "".join(out)


def visible(html: str) -> str:
    """What the reader sees: for length limits and hashtag search."""
    return unescape(re.sub(r"<[^>]+>", "", html))
