"""Builds the Telegram HTML message for a post, respecting Telegram's length limits.

Layout:
    <b>Новий пост від Сомюля в X</b>

    original text

    🇺🇦 Переклад:       (bold)
    | translation      (a quote block, so it stands apart from the original)

    #Kyuho #Juho (hashtags)
    Дивитись (link to the source)
    @channel
"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape

from .models import Post
from .translate import Translation

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
PART_OVERHEAD = 18  # the translation heading and line breaks that surround each body part


@dataclass
class Rendered:
    caption: str  # goes with the media (or is the whole message when there's no media)
    followup: str = ""  # separate text message when the text doesn't fit into a caption


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + "…"


def _body_parts(post: Post, tr: Translation) -> list[tuple[str, str]]:
    """(plain text, template) pairs; the template wraps the escaped text."""
    parts = []
    if post.text.strip():
        parts.append((post.text.strip(), "{}"))
    if tr.romanized:
        parts.append((tr.romanized, "<i>{}</i>"))
    if tr.text:
        parts.append((tr.text, "\n<b>🇺🇦 Переклад:</b>\n<blockquote>{}</blockquote>"))
    return parts


def _visible_length(parts: list[tuple[str, str]]) -> int:
    return sum(len(text) + PART_OVERHEAD for text, _ in parts)


def _render_body(parts: list[tuple[str, str]], budget: int) -> str:
    if _visible_length(parts) > budget and parts:
        # Shrink every part in proportion, keeping the separators' allowance.
        room = max(budget - PART_OVERHEAD * len(parts), 0)
        chars = sum(len(text) for text, _ in parts)
        parts = [(_shorten(text, room * len(text) // chars), tpl) for text, tpl in parts]
    return "\n".join(tpl.format(escape(text, quote=False)) for text, tpl in parts)


def render(post: Post, tr: Translation, channel: dict, has_media: bool) -> Rendered:
    handle = channel["chat_id"]
    # Hand-written posts may have neither a headline nor a source link.
    header = f"<b>{escape(post.label, quote=False)}</b>" if post.label else ""
    if post.subtitle:
        header += f"\n<i>{escape(post.subtitle, quote=False)}</i>"
    if post.context:
        # The same quote block as the translation, so it reads as someone else's words.
        header += f"\n\n<blockquote>{escape(post.context, quote=False)}</blockquote>"
    tags = " ".join(f"#{tag}" for tag in post.tags)
    tag_line = f"{tags}\n" if tags else ""
    link, link_length = "", len("Дивитись\n")
    if post.url and post.more_urls:
        names = [(f"відео {n}", url) for n, url in enumerate([post.url, *post.more_urls], 1)]
        link = "Дивитись: " + " · ".join(f'<a href="{escape(url)}">{name}</a>' for name, url in names) + "\n"
        link_length = len("Дивитись: \n") + sum(len(name) + 3 for name, _ in names)
    elif post.url:
        link = f'<a href="{escape(post.url)}">Дивитись</a>\n'
    footer = f"{escape(tag_line, quote=False)}{link}{escape(handle, quote=False)}"

    # Visible length of what surrounds the body, plus the blank lines around it.
    frame = len(post.label) + len(post.subtitle) + len(post.context) + 3 + len(tag_line) + link_length + len(handle) + 4

    def join(body: str) -> str:
        return "\n\n".join(part for part in (header, body, footer) if part)

    parts = _body_parts(post, tr)
    limit = CAPTION_LIMIT if has_media else MESSAGE_LIMIT
    if _visible_length(parts) <= limit - frame or not has_media:
        return Rendered(join(_render_body(parts, limit - frame)))

    # Too long for a caption. Best case: the original stays with the media and the
    # translation follows as a reply to it.
    original, translation = parts[:-1], parts[-1:]
    if tr.text and original and _visible_length(original) <= CAPTION_LIMIT - frame:
        followup = _render_body(translation, MESSAGE_LIMIT - 10).lstrip("\n")
        return Rendered(join(_render_body(original, CAPTION_LIMIT - frame)), followup)

    # Even the original is too long: media gets the short version, all text goes after it.
    return Rendered(join(""), _render_body(parts, MESSAGE_LIMIT - 10))
