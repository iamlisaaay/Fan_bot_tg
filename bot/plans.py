"""Planned posts written by the admin, all kept in one list and editable the same way.

Three kinds:
  once    – /plan 25.01.2027 18:00 + text: goes out once at that time (e.g. "the tour starts today").
  yearly  – /history 12.02.2026 + text: every year on that day, "N years ago" over the text.
  fact    – /fact + text: a pool of facts; one goes out each week, every fact only once.
  piece   – /piece 25.12.2026 18:00 + title line + text: "Piece of history #N – title", numbered
            by the bot in the order they go out.

Each can carry photos or videos sent with the command. /plans lists everything; /plantext,
/planmedia, /plandate, /planpreview and /delplan change any of them by number.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, time, timedelta
from html import escape
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from .entities import to_html, visible
from .enrich import tags_for
from .state import State
from .telegram import Telegram, TelegramError

log = logging.getLogger(__name__)

KYIV = ZoneInfo("Europe/Kyiv")
CAPTION_LIMIT = 1024
TEXT_LIMIT = 4096
GROUP_KINDS = ("photo", "video")  # what Telegram lets us mix in one album
WEEKDAYS = ["понеділок", "вівторок", "середу", "четвер", "п'ятницю", "суботу", "неділю"]
WHEN = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+(\d{1,2}):(\d{2}))?")

COMMANDS = ("/plan", "/history", "/fact", "/piece", "/plans", "/plantext", "/planmedia", "/plandate",
            "/planpreview", "/delplan")

HELP = (
    "Заплановані пости:\n"
    "/plan 25.01.2027 18:00 + текст з нового рядка – пост один раз у цей час (без часу – о 10:00)\n"
    "/history 12.02.2026 + текст – «цей день в історії»: щороку в цей день «N років тому» і твій текст\n"
    "/fact + текст – цікавий факт; щотижня виходить один, кожен лише раз\n"
    "/piece 25.12.2026 18:00 + з нового рядка заголовок (Сеул, 2010) + далі текст – "
    "«Piece of history #N – Сеул, 2010», номер бот ставить сам\n"
    "До кожної можна прикріпити фото чи відео (кілька – альбомом).\n"
    "/plans – список з номерами\n"
    "/plantext 3 + текст – замінити текст\n"
    "/planmedia 3 + фото – замінити фото (без фото – прибрати)\n"
    "/plandate 3 26.01.2027 19:00 – змінити дату\n"
    "/planpreview 3 – показати мені, як виглядатиме пост\n"
    "/delplan 3 – видалити"
)


def years_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "рік"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "роки"
    return "років"


class Plans:
    def __init__(self, path: Path, cfg: dict):
        self.state = State(path)
        self.state.data.setdefault("plans", [])
        self.state.data.setdefault("next_id", 1)
        self.state.data.setdefault("done", [])
        self.state.data.setdefault("facts_posted", [])
        self.state.data.setdefault("pieces_posted", 0)
        settings = cfg.get("plans", {})
        self.hour = int(settings.get("hour", 10))
        self.fact_weekday = int(settings.get("fact_weekday", 5))  # 0 = Monday; Saturday by default
        self.fact_hour = int(settings.get("fact_hour", 12))
        self.cfg = cfg
        self.lock = threading.Lock()

    @property
    def items(self) -> list[dict]:
        return self.state.data["plans"]

    def _find(self, number: int) -> Optional[dict]:
        return next((p for p in self.items if p["id"] == number), None)

    def _save(self) -> None:
        self.state.data["done"] = self.state.data["done"][-300:]
        self.state.save()

    # --- what a post looks like ----------------------------------------------------

    def caption(self, plan: dict, chat_id: str, today: date) -> str:
        parts = []
        # Texts are kept as Telegram HTML (links and bold survive); plans from before that are plain.
        text = plan.get("text", "") if plan.get("html") else escape(plan.get("text", ""), quote=False)
        if plan["kind"] == "piece":
            title, _, text = text.partition("\n")
            parts.append(f"<b>Piece of history #{self.piece_number(plan)} – {title.strip()}</b>")
        elif plan["kind"] == "yearly":
            years = max(1, self._next_yearly(plan, today)[1])
            parts.append(f"<b>Цей день в історії: {years} {years_word(years)} тому</b>")
        elif plan["kind"] == "fact":
            parts.append("<b>Цікавий факт</b>")
        if text.strip():
            parts.append(text.strip())
        tags = (["pieceofhistory"] if plan["kind"] == "piece" else []) + tags_for(self.cfg, visible(text))
        footer = escape(chat_id)
        if tags:  # hashtags sit right above the channel name, like in the other posts
            footer = " ".join(f"#{t}" for t in tags) + "\n" + footer
        parts.append(footer)
        return "\n\n".join(parts)

    def send(self, telegram: Telegram, plan: dict, chat_id: str, today: date) -> None:
        caption = self.caption(plan, telegram.chat_id, today)
        media = [tuple(m) for m in plan.get("media", [])]
        if len(media) > 1:
            group = [{"type": kind, "media": file_id} for kind, file_id in media[:10]]
            group[0].update(caption=caption, parse_mode="HTML")
            telegram._call("sendMediaGroup", {"chat_id": chat_id, "media": json.dumps(group)})
        elif media:
            kind, file_id = media[0]
            telegram._call(f"send{kind.capitalize()}",
                           {"chat_id": chat_id, kind: file_id, "caption": caption, "parse_mode": "HTML"})
        else:
            telegram._send_text(caption, chat_id=chat_id)

    def too_long(self, plan: dict) -> str:
        """An error to show the admin, or "" when the post fits Telegram's limits."""
        length = len(visible(self.caption(plan, self.cfg.get("channel", {}).get("chat_id", ""), date(2100, 1, 1))))
        limit = CAPTION_LIMIT if plan.get("media") else TEXT_LIMIT
        if length <= limit:
            return ""
        where = "під фото" if plan.get("media") else "в пості"
        return f"Задовго: {length} символів, а {where} влазить {limit}. Скороти на {length - limit}."

    # --- when ----------------------------------------------------------------------

    def _next_yearly(self, plan: dict, today: date) -> tuple[date, int]:
        start = date.fromisoformat(plan["date"])
        year = max(today.year, start.year + 1)
        while True:
            try:
                day = start.replace(year=year)
            except ValueError:  # 29 February
                day = date(year, 3, 1)
            if day >= today:
                return day, year - start.year
            year += 1

    @staticmethod
    def _at(plan: dict) -> str:
        return f"{plan['date']} {plan.get('time', '')}"

    def piece_number(self, plan: dict) -> int:
        """The number it went out with, or the one it will get if the pieces go out in date order."""
        if "number" in plan:
            return plan["number"]
        # By id, because the plan may be a not-yet-saved copy (when adding or editing).
        mine = (self._at(plan), plan.get("id", 10 ** 9))
        earlier = [p for p in self.items if p["kind"] == "piece" and "number" not in p
                   and p["id"] != plan.get("id") and (self._at(p), p["id"]) < mine]
        return self.state.data["pieces_posted"] + 1 + len(earlier)

    def _next_fact_day(self, today: date) -> date:
        return today + timedelta(days=(self.fact_weekday - today.weekday()) % 7)

    def when(self, plan: dict, now: datetime) -> str:
        today = now.date()
        if plan["kind"] in ("once", "piece"):
            moment = f"{date.fromisoformat(plan['date']):%d.%m.%Y} о {plan.get('time', f'{self.hour}:00')}"
            if plan["kind"] == "piece":
                moment = f"#{self.piece_number(plan)}, {moment}" + (" (вже вийшов)" if "number" in plan else "")
            return moment
        if plan["kind"] == "yearly":
            day, years = self._next_yearly(plan, today)
            return f"щороку {day:%d.%m}, найближче {day:%d.%m.%Y} ({years} {years_word(years)})"
        if plan["id"] in self.state.data["facts_posted"]:
            return "вже вийшов"
        queue = [p["id"] for p in self.items if p["kind"] == "fact" and p["id"] not in self.state.data["facts_posted"]]
        first = self._next_fact_day(today)
        if first == today and (now.hour >= self.fact_hour or f"fact-week:{today.isoformat()}" in self.state.data["done"]):
            first += timedelta(weeks=1)  # this week's slot has passed
        day = first + timedelta(weeks=queue.index(plan["id"]))
        return f"{day:%d.%m.%Y} о {self.fact_hour}:00 (факти щотижня в {WEEKDAYS[self.fact_weekday]})"

    # --- the daily round -------------------------------------------------------------

    def tick(self, telegram: Telegram, now: Optional[datetime] = None) -> None:
        now = (now or datetime.now(KYIV)).astimezone(KYIV)
        today = now.date()
        with self.lock:
            for plan in list(self.items):
                key = self._due_key(plan, now)
                if not key or key in self.state.data["done"]:
                    continue
                self.state.data["done"].append(key)
                if plan["kind"] == "fact":
                    self.state.data["facts_posted"].append(plan["id"])
                if plan["kind"] == "piece":
                    plan["number"] = self.piece_number(plan)
                    self.state.data["pieces_posted"] = max(self.state.data["pieces_posted"], plan["number"])
                self._save()
                try:
                    self.send(telegram, plan, telegram.chat_id, today)
                except TelegramError as exc:
                    telegram.alert_admin(f"⚠️ Не вдалось опублікувати запланований пост №{plan['id']}: {exc}")

    def _due_key(self, plan: dict, now: datetime) -> str:
        today = now.date()
        if plan["kind"] in ("once", "piece"):
            hour, minute = map(int, plan.get("time", f"{self.hour}:00").split(":"))
            at = datetime.combine(date.fromisoformat(plan["date"]), time(hour, minute), KYIV)
            # Late by up to a day still goes out (the bot may have been asleep), older plans don't.
            return f"{plan['kind']}:{plan['id']}" if at <= now < at + timedelta(days=1) else ""
        if plan["kind"] == "yearly":
            day, years = self._next_yearly(plan, today)
            return f"yearly:{plan['id']}:{day.year}" if day == today and now.hour >= self.hour else ""
        if today.weekday() != self.fact_weekday or now.hour < self.fact_hour:
            return ""
        if plan["id"] in self.state.data["facts_posted"]:
            return ""
        slot = datetime.combine(today, time(self.fact_hour), KYIV)
        if datetime.fromisoformat(plan.get("added", "2000-01-01T00:00:00+02:00")) >= slot:
            return ""  # added after this week's slot: it waits for the next one
        return f"fact-week:{today.isoformat()}"

    # --- commands ----------------------------------------------------------------------

    def handle(self, telegram: Telegram, text: str, media: list[tuple[str, str]],
               now: Optional[datetime] = None, entities: Optional[list[dict]] = None) -> Optional[str]:
        """The reply to an admin command, or None when it isn't a plans command.

        `entities` is the message's formatting; texts are stored as HTML so links and bold stay.
        """
        now = (now or datetime.now(KYIV)).astimezone(KYIV)
        text = to_html(text, entities)
        first, _, rest = text.strip().partition("\n")
        command, _, args = first.strip().partition(" ")
        command = command.split("@")[0].lower()
        if command not in COMMANDS:
            return None
        media = [(k, f) for k, f in media if k in GROUP_KINDS]
        body = rest.strip()
        with self.lock:
            if command in ("/plan", "/history", "/piece"):
                return self._add_dated(command, args.strip(), body, media, now)
            if command == "/fact":
                return self._add({"kind": "fact", "html": True, "text": "\n".join(x for x in (args.strip(), body) if x),
                                  "media": media}, now)
            if command == "/plans":
                return self.listing(now)
            number_text, _, inline = args.strip().partition(" ")
            if not number_text.isdigit():
                return f"Напиши номер: {command} 3. Список: /plans"
            plan = self._find(int(number_text))
            if not plan:
                return f"Запланованого поста №{number_text} немає. Список: /plans"
            if command == "/delplan":
                self.items.remove(plan)
                self._save()
                return f"Видалила: {self.describe(plan, now)}"
            if command == "/planpreview":
                try:
                    self.send(telegram, plan, telegram.admin_chat_id, now.date())
                except TelegramError as exc:
                    return f"Не вдалось показати пост: {exc}"
                return f"Так вийде пост: {self.when(plan, now)}"
            return self._edit(command, plan, "\n".join(x for x in (inline.strip(), body) if x), media, now)

    def _add_dated(self, command: str, args: str, body: str, media: list, now: datetime) -> str:
        match = WHEN.match(args)
        example = {"/plan": "/plan 25.01.2027 18:00", "/history": "/history 12.02.2026",
                   "/piece": "/piece 25.12.2026 18:00"}[command]
        if not match:
            return f"Напиши дату так: {example}, а текст – з нового рядка.\n\n{HELP}"
        try:
            day = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
            at = time(int(match.group(4)), int(match.group(5))) if match.group(4) else time(self.hour)
        except ValueError:
            return f"Не розумію дату: {match.group(0)}"
        text = "\n".join(x for x in (args[match.end():].strip(), body) if x)
        if command == "/piece" and not text:
            return "Напиши з нового рядка заголовок (наприклад: Сеул, 2010), а під ним текст."
        if not text and not media:
            return f"А що публікувати? Текст пиши з нового рядка після {example}."
        if command in ("/plan", "/piece"):
            if datetime.combine(day, at, KYIV) <= now:
                return "Ця дата вже минула."
            plan = {"kind": "once" if command == "/plan" else "piece", "html": True, "date": day.isoformat(), "time": f"{at:%H:%M}", "text": text, "media": media}
        else:
            if day >= now.date():
                return "Для «цього дня в історії» потрібна дата, яка вже була."
            plan = {"kind": "yearly", "html": True, "date": day.isoformat(), "text": text, "media": media}
        return self._add(plan, now)

    def _add(self, plan: dict, now: datetime) -> str:
        if not plan["text"] and not plan["media"]:
            return "А що публікувати? Текст пиши в тому ж повідомленні.\n\n" + HELP
        error = self.too_long(plan)
        if error:
            return error
        plan["added"] = now.isoformat(timespec="seconds")
        plan["id"] = self.state.data["next_id"]
        self.state.data["next_id"] += 1
        self.items.append(plan)
        self._save()
        return f"Додала: {self.describe(plan, now)}\nПодивитись: /planpreview {plan['id']}"

    def _edit(self, command: str, plan: dict, text: str, media: list, now: datetime) -> str:
        changed = dict(plan)
        if command == "/plantext":
            if not text:
                return "Напиши новий текст після номера: /plantext 3 і з нового рядка текст"
            changed["text"] = text
            changed["html"] = True
        elif command == "/planmedia":
            changed["media"] = media
        elif command == "/plandate":
            match = WHEN.fullmatch(text.strip())
            if not match:
                return "Напиши так: /plandate 3 26.01.2027 19:00"
            if plan["kind"] == "fact":
                return "У фактів немає дати: вони виходять по черзі щотижня."
            try:
                day = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
                at = time(int(match.group(4)), int(match.group(5))) if match.group(4) else None
            except ValueError:
                return f"Не розумію дату: {text}"
            changed["date"] = day.isoformat()
            if at and plan["kind"] in ("once", "piece"):
                changed["time"] = f"{at:%H:%M}"
        error = self.too_long(changed)
        if error:
            return error
        plan.update(changed)
        self._save()
        return f"Змінила: {self.describe(plan, now)}"

    def describe(self, plan: dict, now: datetime) -> str:
        names = {"once": "пост", "yearly": "цей день", "fact": "факт", "piece": "piece of history"}
        first_line = (visible(plan["text"]) if plan.get("html") else plan.get("text", "")).split("\n")[0]
        short = first_line[:50] + ("…" if len(first_line) > 50 else "")
        media = f" 🖼×{len(plan['media'])}" if len(plan.get("media", [])) > 1 else (" 🖼" if plan.get("media") else "")
        return f"№{plan['id']} {names[plan['kind']]}, {self.when(plan, now)}: {short}{media}"

    def listing(self, now: datetime) -> str:
        if not self.items:
            return "Запланованих постів немає.\n\n" + HELP
        order = {"once": 0, "piece": 0, "yearly": 1, "fact": 2}
        items = sorted(self.items, key=lambda p: (order[p["kind"]], p.get("date", ""), p["id"]))
        return "\n".join(self.describe(p, now) for p in items)
