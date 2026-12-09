"""The archive: old posts queued by the admin and published one a day, in the evening.

Two kinds of items:
- a YouTube link: the bot looks up the title and channel itself;
- a manual post: photos/videos with the original text, sent to the bot. The bot then
  asks with buttons who posted it and where, shows a preview, and queues it.

The queue lives in state/archive.json, saved to GitHub like the other state files.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import requests

from .enrich import kyiv_time, tags_for
from .formatting import render
from .models import Media, Post, headline
from .state import State
from .telegram import Telegram, TelegramError
from .translate import Translation, translate

log = logging.getLogger(__name__)
KYIV_TZ = "Europe/Kyiv"
YOUTUBE_ID = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/))([\w-]{11})")
PLATFORMS = {"ig": "Instagram", "x": "X", "yt": "YouTube", "tt": "TikTok", "other": ""}

HELP = (
    "Архів (один пост щодня о {hour}:00)\n"
    "/archive + посилання на YouTube, кожне з нового рядка – додати відео\n"
    "/archive як підпис до фото/відео/альбому – додати свій пост; під командою – текст оригіналу. "
    "Далі я спитаю кнопками, хто й де це опублікував\n"
    "/queue – що в черзі\n"
    "/unqueue 3 – прибрати №3 з черги (можна 1-5)"
)


def video_id(url: str) -> Optional[str]:
    match = YOUTUBE_ID.search(url)
    return match.group(1) if match else None


def youtube_info(vid: str) -> dict:
    """Title and channel through oEmbed: no key, and it works from servers."""
    response = requests.get(
        "https://www.youtube.com/oembed",
        params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


class Archive:
    def __init__(self, path: Path, cfg: dict):
        self.cfg = cfg
        self.state = State(path)
        self.lock = threading.RLock()
        data = self.state.data
        data.setdefault("queue", [])
        data.setdefault("next_id", 1)
        data.setdefault("last_day", "")
        data.setdefault("empty_noted", True)  # say "it ran out" only after something was queued

    @property
    def queue(self) -> list[dict]:
        return self.state.data["queue"]

    @property
    def hour(self) -> int:
        return (self.cfg.get("archive") or {}).get("hour", 19)

    def _new_item(self, **fields) -> dict:
        item = {"id": self.state.data["next_id"], "ready": False, **fields}
        self.state.data["next_id"] += 1
        return item

    def accounts(self) -> list[dict]:
        return [a for a in self.cfg.get("accounts", []) if not a.get("only_mentions")]

    def account_by_youtube(self, author_url: str, author_name: str) -> dict:
        handle = author_url.rstrip("/").rsplit("/", 1)[-1].lower()
        for account in self.cfg.get("accounts", []):
            if str(account.get("youtube", "")).lower() == handle:
                return account
        return {"name": author_name}

    # --- adding -------------------------------------------------------------------

    def add_links(self, text: str) -> str:
        ids = list(dict.fromkeys(filter(None, (video_id(word) for word in text.split()))))
        if not ids:
            return HELP.format(hour=self.hour)
        added, problems = [], []
        for vid in ids:
            if any(item.get("video") == vid for item in self.queue):
                problems.append(f"Вже в черзі: {vid}")
                continue
            try:
                info = youtube_info(vid)
            except (requests.RequestException, ValueError) as exc:
                problems.append(f"Не знайшла відео {vid}: {exc}")
                continue
            account = self.account_by_youtube(info.get("author_url", ""), info.get("author_name", ""))
            added.append(self._new_item(kind="youtube", video=vid, text=info.get("title", ""),
                                        author=account["name"], platform="YouTube", ready=True))
        with self.lock:
            self.queue.extend(added)
            if added:
                self.state.data["empty_noted"] = False
                self.state.save()
        lines = [f"Додала: {self.describe(item)}" for item in added]
        return "\n".join(lines + problems + ([self.summary()] if added else []))

    def add_manual(self, media: list[tuple[str, str]], text: str) -> dict:
        """Queued but not ready: the author and platform are asked with buttons next."""
        with self.lock:
            item = self._new_item(kind="manual", media=[list(m) for m in media], text=text.strip(),
                                  author="", platform="")
            self.queue.append(item)
            self.state.save()
            return item

    def author_buttons(self, item: dict) -> dict:
        rows = [[{"text": a["name"], "callback_data": f"arc:a:{item['id']}:{i}"}]
                for i, a in enumerate(self.accounts())]
        rows.append([{"text": "Скасувати", "callback_data": f"arc:x:{item['id']}"}])
        return {"inline_keyboard": rows}

    def platform_buttons(self, item: dict) -> dict:
        names = {"ig": "Instagram", "x": "X", "yt": "YouTube", "tt": "TikTok", "other": "Інше / не писати"}
        row = [{"text": label, "callback_data": f"arc:p:{item['id']}:{code}"} for code, label in names.items()]
        return {"inline_keyboard": [row[:3], row[3:]]}

    def on_button(self, data: str) -> tuple[str, Optional[dict], Optional[dict]]:
        """Returns (text for the button message, next keyboard or None, item to preview or None)."""
        kind, _, rest = data.partition(":")
        item_id, _, value = rest.partition(":")
        with self.lock:
            item = self.find(int(item_id)) if item_id.isdigit() else None
            if not item:
                return "Цього поста вже немає в черзі.", None, None
            if kind == "x":
                self.queue.remove(item)
                self.state.save()
                return "Скасовано, з черги прибрала.", None, None
            if kind == "a":
                accounts = self.accounts()
                if not value.isdigit() or int(value) >= len(accounts):
                    return "Не знайшла такий акаунт.", None, None
                item["author"] = accounts[int(value)]["name"]
                self.state.save()
                return f"Автор: {item['author']}. Де це було опубліковано?", self.platform_buttons(item), None
            if kind == "p" and value in PLATFORMS:
                item["platform"] = PLATFORMS[value]
                item["ready"] = True
                self.state.data["empty_noted"] = False
                self.state.save()
                return f"Додала в архів: {self.describe(item)}\n{self.summary()}", None, item
        return "Не зрозуміла кнопку.", None, None

    # --- managing -----------------------------------------------------------------

    def find(self, item_id: int) -> Optional[dict]:
        return next((i for i in self.queue if i["id"] == item_id), None)

    def remove(self, numbers: list[int]) -> str:
        with self.lock:
            lines = []
            for n in numbers:
                item = self.find(n)
                if item:
                    self.queue.remove(item)
                    lines.append(f"Прибрала: {self.describe(item)}")
                else:
                    lines.append(f"№{n} у черзі немає")
            self.state.save()
            return "\n".join(lines)

    def describe(self, item: dict) -> str:
        what = "відео" if item["kind"] == "youtube" else f"пост, {len(item.get('media', []))} медіа"
        title = (item.get("text") or "без тексту").split("\n")[0][:60]
        author = item.get("author") or "автор не вибраний"
        return f"№{item['id']} {author} ({what}): {title}"

    def ready(self) -> list[dict]:
        return [i for i in self.queue if i.get("ready")]

    def summary(self) -> str:
        count = len(self.ready())
        if not count:
            return "Черга порожня."
        last = self._today() + timedelta(days=count - (1 if self._posts_today() else 0))
        return f"У черзі {count}, вистачить до {last:%d.%m}."

    def listing(self) -> str:
        with self.lock:
            if not self.queue:
                return "Черга архіву порожня.\n\n" + HELP.format(hour=self.hour)
            return "\n".join(self.describe(i) for i in self.queue) + "\n\n" + self.summary()

    def _now(self) -> datetime:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(KYIV_TZ))

    def _today(self) -> date:
        return self._now().date()

    def _posts_today(self) -> bool:
        """Whether today's archive post is still to come."""
        return self._now().hour < self.hour and self.state.data["last_day"] != self._today().isoformat()

    # --- publishing ---------------------------------------------------------------

    def build(self, item: dict) -> tuple[Post, Translation]:
        account = next((a for a in self.cfg.get("accounts", []) if a["name"] == item["author"]),
                       {"name": item["author"] or "Madmans Esprit"})
        noun = "Архівне відео" if item["kind"] == "youtube" else "Архівний пост"
        label = headline(account, noun, item["platform"]) if item["platform"] else (
            f"{noun} від {account['from']}" if account.get("from") else f"{noun} {account['name']}")
        url = f"https://www.youtube.com/watch?v={item['video']}" if item["kind"] == "youtube" else ""
        post = Post(id=f"archive:{item['id']}", source_key="archive", author=account["name"],
                    label=label, url=url, text=item.get("text", ""))
        if "translation" in item:
            translation = Translation(item["translation"])
        else:
            translation = translate(post.text, self.cfg.get("translation", {}))
            item["translation"] = translation.text
        post.tags = tags_for(self.cfg, post.text, account["name"])
        post.text = kyiv_time(post.text)
        translation.text = kyiv_time(translation.text)
        return post, translation

    def send(self, telegram: Telegram, item: dict, chat_id: Optional[str] = None) -> None:
        """Publishes to the channel, or sends a preview to chat_id."""
        post, translation = self.build(item)
        media = item.get("media") or []
        if item["kind"] == "youtube":
            vid = item["video"]
            youtube_media = [Media(kind="photo", url=f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg",
                                   thumbnail=f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")]
            rendered = render(post, translation, self.cfg["channel"], has_media=True)
            if chat_id:
                telegram._send_text(rendered.caption, chat_id=chat_id)
            else:
                telegram.send_post(rendered, youtube_media)
            return
        rendered = render(post, translation, self.cfg["channel"], has_media=bool(media))
        telegram.send_by_file_id(chat_id or telegram.chat_id, [tuple(m) for m in media], rendered)

    def tick(self, telegram: Telegram, now: Optional[datetime] = None) -> None:
        now = now or self._now()
        today = now.date().isoformat()
        with self.lock:
            if now.hour < self.hour or self.state.data["last_day"] == today:
                return
            ready = self.ready()
            if not ready:
                if not self.state.data["empty_noted"]:
                    self.state.data["empty_noted"] = True
                    self.state.save()
                    telegram.alert_admin("Архів закінчився: сьогодні архівного поста не було. Підкинь ще: /archive")
                return
            item = ready[0]
            self.state.data["last_day"] = today  # set first: a failure must not repeat every 10 minutes
            try:
                self.send(telegram, item)
                self.queue.remove(item)
            except TelegramError as exc:
                telegram.alert_admin(f"⚠️ Не вдалось опублікувати архівний пост №{item['id']}: {exc}")
            self.state.save()
            if len(ready) == 2:
                telegram.alert_admin("В архіві лишився один пост, на завтра. Підкинь ще: /archive")
