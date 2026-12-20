"""Hand-written posts: send a post to the bot, check the preview, approve it with a button.

Runs as one short pass on each GitHub Actions run, so replies take up to ~15 minutes.
Nothing is stored between runs: Telegram keeps unprocessed updates for 24 hours, and
approving copies the preview messages themselves, whose ids travel in the button.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys

from dotenv import load_dotenv

from . import events as dates
from . import promo
from .archive import HELP as archive_help
from .plans import HELP as plans_help, Plans
from .archive import Archive
from .__main__ import ROOT, load_config
from .enrich import kyiv_time, tags_for
from .formatting import render
from .models import Post
from .telegram import Telegram, TelegramError
from .translate import translate

log = logging.getLogger("bot.compose")
HELP = (
    "Надішли мені пост: текст, фото, альбом, відео або файл.\n"
    "Я перевіряю повідомлення раз на 15 хвилин, тому показую чернетку й публікую не одразу.\n"
    "У канал пост іде лише після кнопки «Опублікувати». Якщо терміново, публікуй сама.\n\n"
    "Якщо останній рядок — це лише посилання, воно стане посиланням «Дивитись».\n"
    "Щоб фото не стискались, надсилай їх файлами."
)
MEDIA_KINDS = ("video", "animation", "document", "audio")


def extract_media(message: dict) -> list[tuple[str, str]]:
    if message.get("photo"):
        return [("photo", message["photo"][-1]["file_id"])]  # the last size is the largest
    return [(kind, message[kind]["file_id"]) for kind in MEDIA_KINDS if message.get(kind)]


def split_source_link(text: str) -> tuple[str, str]:
    """A last line that's only a URL becomes the source link."""
    lines = text.rstrip().split("\n")
    if re.fullmatch(r"https?://\S+", lines[-1].strip()):
        return "\n".join(lines[:-1]).rstrip(), lines[-1].strip()
    return text.strip(), ""


def encode_ids(ids: list[int]) -> str:
    # Button data is limited to 64 bytes, so ids are stored as offsets from the first.
    return f"{ids[0]}:" + ",".join(str(i - ids[0]) for i in ids)


def decode_ids(data: str) -> list[int]:
    first, offsets = data.split(":")
    return [int(first) + int(offset) for offset in offsets.split(",")]


class Composer:
    def __init__(self, telegram: Telegram, cfg: dict, admin_id: str,
                 events: "dates.Events | None" = None, archive: "Archive | None" = None,
                 plans: "Plans | None" = None):
        self.telegram = telegram
        self.plans = plans
        self.events = events
        self.archive = archive
        self.cfg = cfg
        self.admin_id = str(admin_id)
        self.albums: dict[str, list[dict]] = {}
        self.handled: set[str] = set()  # several clicks can arrive within one pass

    def handle(self, update: dict) -> None:
        if "callback_query" in update:
            self._on_button(update["callback_query"])
        elif "message" in update:
            self._on_message(update["message"])

    def _on_message(self, message: dict) -> None:
        # Anyone can find the bot; only the owner may post through it.
        if str(message.get("from", {}).get("id")) != self.admin_id:
            return
        text = message.get("text") or message.get("caption") or ""
        if message.get("media_group_id"):
            # Telegram delivers an album as separate messages; collect them first.
            self.albums.setdefault(message["media_group_id"], []).append(message)
        elif text.startswith("/"):
            self._command(text, extract_media(message), message.get("entities") or message.get("caption_entities"))
        else:
            self._make_draft([message])

    def _command(self, text: str, media: list[tuple[str, str]], entities: list[dict] | None = None) -> None:
        command = text.strip().split()[0].split("@")[0].lower()
        if command == "/promo":
            self._promo(text, media, entities)
            return
        if self.archive and command in ("/archive", "/queue", "/unqueue", "/date"):
            self._archive_command(command, text.strip()[len(text.strip().split()[0]):], media)
            return
        reply = self.plans.handle(self.telegram, text, media, entities=entities) if self.plans else None
        if reply:
            self._say(reply)
            return
        if self.events:
            photo = next((file_id for kind, file_id in media if kind in ("photo", "document")), "")
            photos = [file_id for kind, file_id in media if kind == "photo"]
            reply = dates.handle_command(self.events, self.telegram, text, photo, photos)
        extra = "\n\n" + dates.HELP if self.events else ""
        extra += "\n\nРекламний пост з кнопками: /promo (напиши без тексту – покажу, як)"
        extra += "\n\n" + archive_help.format(hour=self.archive.hour) if self.archive else ""
        extra += "\n\n" + plans_help if self.plans else ""
        self._say(reply or HELP + extra)

    def _archive_command(self, command: str, args: str, media: list[tuple[str, str]]) -> None:
        if command == "/queue":
            self._say(self.archive.listing())
        elif command == "/date":
            number, _, when = args.strip().partition(" ")
            self._say(self.archive.set_date(int(number), when) if number.isdigit()
                      else "Напиши так: /date 3 14.03.2019. Номери: /queue")
        elif command == "/unqueue":
            numbers = dates.parse_numbers(args)
            self._say(self.archive.remove(numbers) if numbers else "Напиши номер: /unqueue 3. Список: /queue")
        elif media:
            item = self.archive.add_manual(media, args)
            self.telegram._call("sendMessage", {
                "chat_id": self.admin_id,
                "text": f"Архівний пост №{item['id']}. Хто це опублікував?",
                "reply_markup": json.dumps(self.archive.author_buttons(item)),
            })
        else:
            self._say(self.archive.add_links(args))

    def flush_albums(self) -> None:
        albums, self.albums = self.albums, {}
        for messages in albums.values():
            messages = sorted(messages, key=lambda m: m["message_id"])
            captioned = next((m for m in messages if m.get("caption")), {})
            caption = captioned.get("caption", "")
            if caption.startswith("/"):
                self._command(caption, [item for m in messages for item in extract_media(m)],
                              captioned.get("caption_entities"))
            else:
                self._make_draft(messages)

    def _make_draft(self, messages: list[dict]) -> None:
        media = [item for m in messages for item in extract_media(m)]
        raw = next((m.get("caption") or m.get("text") for m in messages if m.get("caption") or m.get("text")), "")
        if not media and not raw:
            self._say("Такий тип повідомлення я поки не вмію публікувати.")
            return

        text, link = split_source_link(raw) if raw else ("", "")
        post = Post(id=str(messages[0]["message_id"]), source_key="manual", author="", label="", url=link, text=text)
        translation = translate(text, self.cfg.get("translation", {}))
        post.tags = tags_for(self.cfg, text)
        post.text = kyiv_time(post.text)
        translation.text = kyiv_time(translation.text)
        rendered = render(post, translation, self.cfg["channel"], has_media=bool(media))
        try:
            ids = self.telegram.send_by_file_id(self.admin_id, media, rendered)
        except TelegramError as exc:
            self._say(f"Не вдалось показати чернетку: {exc}")
            return
        encoded = encode_ids(ids)
        self.telegram._call("sendMessage", {
            "chat_id": self.admin_id,
            "text": "Ось так це виглядатиме в каналі. Публікуємо?\nПісля натискання зачекай до 15 хвилин.",
            "reply_markup": json.dumps({"inline_keyboard": [[
                {"text": "✅ Опублікувати", "callback_data": f"pub:{encoded}"},
                {"text": "❌ Скасувати", "callback_data": f"del:{encoded}"},
            ]]}),
        })

    def _promo(self, text: str, media: list[tuple[str, str]], entities: list[dict] | None) -> None:
        parsed = promo.parse(text, entities)
        if not parsed:
            self._say(promo.HELP)
            return
        body, body_entities, keyboard = parsed
        photo = next((file_id for kind, file_id in media if kind == "photo"), "")
        message = {"chat_id": self.admin_id, "reply_markup": json.dumps(keyboard)}
        try:
            if photo:
                preview = self.telegram._call("sendPhoto", {**message, "photo": photo, "caption": body,
                                                            "caption_entities": json.dumps(body_entities)})
            else:
                preview = self.telegram._call("sendMessage", {**message, "text": body,
                                                              "entities": json.dumps(body_entities)})
        except TelegramError as exc:
            self._say(f"Не вдалось показати пост: {exc}")
            return
        # The question replies to the preview, so the button finds the post and its buttons there.
        self.telegram._call("sendMessage", {
            "chat_id": self.admin_id,
            "reply_to_message_id": preview["message_id"],
            "text": "Ось пост з кнопками. Його можна переслати іншим адмінам – кнопки збережуться.\n"
                    "Опублікувати його і в нашому каналі?",
            "reply_markup": json.dumps({"inline_keyboard": [[
                {"text": "✅ Опублікувати", "callback_data": "promo:pub"},
                {"text": "Ні", "callback_data": "promo:no"},
            ]]}),
        })

    def _promo_button(self, query: dict, action: str) -> None:
        preview = query["message"].get("reply_to_message")
        key = f"promo:{query['message']['message_id']}"
        if key in self.handled:
            return  # a double click must not publish twice
        self.handled.add(key)
        done = "❌ Не публікую"
        if action == "pub":
            if not preview:
                self._say("Не знайшла пост. Надішли /promo ще раз.")
                return
            try:
                self.telegram._call("copyMessage", {
                    "chat_id": self.telegram.chat_id, "from_chat_id": self.admin_id,
                    "message_id": preview["message_id"],
                    "reply_markup": json.dumps(preview.get("reply_markup") or {}),
                })
            except TelegramError as exc:
                self.handled.discard(key)
                self._say(f"Не вдалось опублікувати: {exc}")
                return
            done = "✅ Опубліковано"
        self.telegram._call("editMessageText", {
            "chat_id": self.admin_id, "message_id": query["message"]["message_id"], "text": done,
        })

    def _on_button(self, query: dict) -> None:
        if str(query["from"]["id"]) != self.admin_id:
            return
        action, _, encoded = query.get("data", "").partition(":")
        try:
            # Clicks older than a few minutes can't be answered; that's expected here.
            self.telegram._call("answerCallbackQuery", {"callback_query_id": query["id"]})
        except TelegramError:
            pass
        if action == "arc" and self.archive:
            self._archive_button(query, encoded)
            return
        if action == "promo":
            self._promo_button(query, encoded)
            return
        if encoded in self.handled:
            return
        self.handled.add(encoded)

        if action == "pub":
            try:
                self.telegram._call("copyMessages", {
                    "chat_id": self.telegram.chat_id,
                    "from_chat_id": self.admin_id,
                    "message_ids": json.dumps(decode_ids(encoded)),
                })
            except TelegramError as exc:
                log.error("Publishing failed: %s", exc)
                self.handled.discard(encoded)
                self._say(f"Не вдалось опублікувати: {exc}\nМожна натиснути кнопку ще раз.")
                return
        self.telegram._call("editMessageText", {
            "chat_id": self.admin_id,
            "message_id": query["message"]["message_id"],
            "text": "✅ Опубліковано" if action == "pub" else "❌ Скасовано",
        })

    def _archive_button(self, query: dict, data: str) -> None:
        text, keyboard, ready = self.archive.on_button(data)
        edit = {"chat_id": self.admin_id, "message_id": query["message"]["message_id"], "text": text}
        if keyboard:
            edit["reply_markup"] = json.dumps(keyboard)
        self.telegram._call("editMessageText", edit)
        if ready:
            try:
                self.telegram._call("sendMessage", {"chat_id": self.admin_id, "text": "Так він виглядатиме в каналі:"})
                self.archive.send(self.telegram, ready, chat_id=self.admin_id)
            except TelegramError as exc:
                self._say(f"Не вдалось показати попередній перегляд: {exc}")

    def _say(self, text: str) -> None:
        self.telegram._call("sendMessage", {"chat_id": self.admin_id, "text": text})


def run_once(telegram: Telegram, composer: Composer) -> int:
    """Handles everything waiting right now. Returns the number of failed updates."""
    updates = telegram._call("getUpdates", {
        "timeout": 0,
        "allowed_updates": json.dumps(["message", "callback_query"]),
    })
    errors = 0
    for update in updates:
        try:
            composer.handle(update)
        except Exception:  # one bad message must not block the ones after it
            log.exception("Could not handle an update")
            errors += 1
    try:
        composer.flush_albums()
    except Exception:
        log.exception("Could not handle an album")
        errors += 1
    if updates:
        # This is what tells Telegram not to deliver these updates again.
        telegram._call("getUpdates", {"offset": updates[-1]["update_id"] + 1, "timeout": 0})
    log.info("Handled %d updates", len(updates))
    return errors


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    load_dotenv(ROOT / ".env")

    # Pasting into GitHub secrets easily brings a stray space or line break along.
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    admin_id = os.environ.get("TELEGRAM_ADMIN_CHAT_ID", "").strip()
    if not (token and admin_id):
        log.error("TELEGRAM_BOT_TOKEN and TELEGRAM_ADMIN_CHAT_ID must both be set")
        return 2

    cfg = load_config(ROOT / "config.yaml")
    telegram = Telegram(token, cfg["channel"]["chat_id"], admin_id)
    try:
        return 1 if run_once(telegram, Composer(telegram, cfg, admin_id)) else 0
    except TelegramError as exc:
        log.error("Telegram error: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
