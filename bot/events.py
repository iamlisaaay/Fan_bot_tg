"""Upcoming dates: a pinned board in the channel, a post on the day, reminders for the admin.

- Concerts and other events are added through the bot (/event), so they live in
  state/events.json, which the server keeps on GitHub like the other state files.
- Birthdays come from config.yaml and repeat every year.
- The board is one existing channel message that the bot keeps editing, so the
  countdowns stay current without new posts.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from .state import State
from .telegram import Telegram, TelegramError

log = logging.getLogger(__name__)
KYIV = ZoneInfo("Europe/Kyiv")
POST_HOUR = 10  # posts and reminders go out from this hour, Kyiv time
DATE = re.compile(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2}|\d{4}))?")


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def countdown(day: date, today: date) -> str:
    days = (day - today).days
    if days == 0:
        return "сьогодні"
    if days == 1:
        return "завтра"
    return f"через {days} {plural(days, 'день', 'дні', 'днів')}"


def parse_date(text: str, today: date) -> Optional[date]:
    """"14.03.2027", "14.03.27" or "14.03" (the next such day from today)."""
    match = DATE.fullmatch(text.strip())
    if not match:
        return None
    day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
    try:
        if year:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        found = date(today.year, month, day)
        return found if found >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


def album_photos(album: dict) -> list[str]:
    return album.get("photos") or ([album["cover"]] if album.get("cover") else [])


def send_album_post(telegram: Telegram, album: dict, years: int, chat_id: str) -> None:
    """The anniversary post: the cover (or several photos as one album) with the text under it."""
    parts = [f"<b>{years} {years_word(years)} тому вийшов альбом {escape(album['title'])}</b>"]
    if album.get("text"):
        parts.append(escape(album["text"]))
    parts.append(escape(telegram.chat_id))
    caption = "\n\n".join(parts)
    photos = album_photos(album)[:10]
    if len(photos) > 1:
        media = [{"type": "photo", "media": p} for p in photos]
        media[0].update(caption=caption, parse_mode="HTML")
        telegram._call("sendMediaGroup", {"chat_id": chat_id, "media": json.dumps(media)})
    elif photos:
        telegram._call("sendPhoto", {"chat_id": chat_id, "photo": photos[0], "caption": caption, "parse_mode": "HTML"})
    else:
        telegram._send_text(caption, chat_id=chat_id)


def years_word(n: int) -> str:
    return plural(n, "рік", "роки", "років")


def next_anniversary(released: str, today: date) -> tuple[date, int]:
    """The next anniversary of an ISO release date (today counts) and how many years it marks."""
    first = date.fromisoformat(released)
    day = next_birthday(f"{first.day}.{first.month}", today)
    return day, day.year - first.year


def next_birthday(day_month: str, today: date) -> Optional[date]:
    day, month = (int(x) for x in day_month.split("."))
    for year in (today.year, today.year + 1):
        try:
            found = date(year, month, day)
        except ValueError:  # 29.02 in a non-leap year
            found = date(year, 3, 1)
        if found >= today:
            return found
    return None


def show_date(day: date, today: date) -> str:
    # Within a year the day and month are unambiguous; the year would only add noise.
    return f"{day:%d.%m}" if (day - today).days < 365 else f"{day:%d.%m.%Y}"


def full_title(event: dict) -> str:
    return f"{event['group']} – {event['title']}" if event.get("group") else event["title"]


def bold(text: str) -> str:
    return f"<b>{escape(text)}</b>"


def parse_numbers(text: str) -> list[int]:
    """"3", "1-12", "1, 4, 7" or "1 4 7" -> the numbers; [] when it isn't that."""
    numbers = []
    for part in text.replace(",", " ").split():
        part = part.lstrip("№#")
        first, dash, last = part.partition("-")
        if not first.isdigit() or (dash and not last.isdigit()):
            return []
        numbers += range(int(first), int(last or first) + 1)
    return numbers


def message_id_from(text: str) -> Optional[int]:
    """Accepts "123" or a post link like https://t.me/channel/123."""
    match = re.fullmatch(r"(?:https?://)?(?:t\.me/\S+/)?(\d+)/?", text.strip())
    return int(match.group(1)) if match else None


class Events:
    """Shared by the polling thread (commands) and the monitor thread (board, posts)."""

    def __init__(self, path: Path, cfg: dict):
        self.cfg = cfg
        self.state = State(path)
        self.lock = threading.RLock()
        self.board_text = ""  # what the board shows now; kept in memory only
        data = self.state.data
        data.setdefault("events", [])
        data.setdefault("next_id", 1)
        data.setdefault("board_id", (cfg.get("board") or {}).get("message_id"))
        data.setdefault("done", [])  # reminders and day posts already sent
        data.setdefault("albums", [])  # release dates, celebrated every year
        data.setdefault("next_album_id", 1)

    @property
    def events(self) -> list[dict]:
        return self.state.data["events"]

    @property
    def albums(self) -> list[dict]:
        return self.state.data["albums"]

    # --- albums ---------------------------------------------------------------------

    def add_album(self, body: str, cover: str, photos: Optional[list[str]] = None) -> str:
        """"14.03.2014 NACHT" plus optional lines of text for the anniversary post."""
        first, _, text = body.strip().partition("\n")
        when, _, title = first.strip().partition(" ")
        match = DATE.fullmatch(when)
        if not match or not match.group(3) or len(match.group(3)) != 4 or not title.strip():
            return HELP_ALBUM
        try:
            released = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return f"Не розумію дату: {when}"
        with self.lock:
            album = {"id": self.state.data["next_album_id"], "date": released.isoformat(),
                     "title": title.strip(), "text": text.strip(), "cover": cover,
                     "photos": photos or ([cover] if cover else [])}
            self.state.data["next_album_id"] += 1
            self.albums.append(album)
            self.albums.sort(key=lambda a: a["date"][5:])
            self._save()
            return f"Додала: {self.describe_album(album)}"

    def delete_album(self, album_id: int) -> str:
        with self.lock:
            album = next((a for a in self.albums if a["id"] == album_id), None)
            if not album:
                return f"Альбому №{album_id} немає. Список: /albums"
            self.albums.remove(album)
            self._save()
            return f"Видалила: {self.describe_album(album)}"

    def update_album(self, album_id: int, text: Optional[str] = None, cover: Optional[str] = None,
                     photos: Optional[list[str]] = None) -> str:
        with self.lock:
            album = next((a for a in self.albums if a["id"] == album_id), None)
            if not album:
                return f"Альбому №{album_id} немає. Список: /albums"
            if text is not None:
                album["text"] = text.strip()
            if cover is not None:
                album["cover"] = cover
                album["photos"] = photos or [cover]
            self._save()
            count = len(album_photos(album))
            what = (f"Фото додала ({count})" if count > 1 else "Обкладинку додала") if cover is not None else "Опис оновила"
            return f"{what}: {self.describe_album(album)}"

    def preview_album(self, telegram: Telegram, album_id: int, today: date) -> str:
        """Sends the admin the anniversary post as it will look on the next anniversary."""
        album = next((a for a in self.albums if a["id"] == album_id), None)
        if not album:
            return f"Альбому №{album_id} немає. Список: /albums"
        day, years = next_anniversary(album["date"], today)
        if years < 1:  # released today: the first anniversary is a year away
            day, years = day.replace(year=day.year + 1), 1
        try:
            send_album_post(telegram, album, years, telegram.admin_chat_id)
        except TelegramError as exc:
            return f"Не вдалось показати пост: {exc}"
        return f"Так вийде пост {day:%d.%m.%Y} о {POST_HOUR}:00."

    def album_listing(self) -> str:
        with self.lock:
            if not self.albums:
                return HELP_ALBUM
            return "\n".join(self.describe_album(a) for a in self.albums)

    @staticmethod
    def describe_album(album: dict) -> str:
        count = len(album_photos(album))
        extras = (f" 🖼{'×' + str(count) if count > 1 else ''}" if count else "") + (" 📝" if album.get("text") else "")
        return f"№{album['id']} {date.fromisoformat(album['date']):%d.%m.%Y} {album['title']}{extras}"

    def _save(self) -> None:
        self.state.data["done"] = self.state.data["done"][-200:]
        self.state.save()

    # --- commands -------------------------------------------------------------------

    def add(self, body: str, poster: str, today: date) -> str:
        """Each line starting with a date is an event; other lines are its day-post text.

        A line without a date before the first event names the group, e.g. a tour.
        """
        added, problems = [], []
        group = ""
        with self.lock:
            current = None
            for line in body.strip().split("\n"):
                first, _, rest = line.strip().partition(" ")
                day = parse_date(first, today) if DATE.fullmatch(first) else None
                if DATE.fullmatch(first) and day is None:
                    problems.append(f"Не розумію дату: {first}")
                    current = None
                elif day:
                    if not rest.strip():
                        problems.append(f"Немає назви для {first}")
                        current = None
                        continue
                    current = {"id": self.state.data["next_id"], "date": day.isoformat(),
                               "title": rest.strip(), "group": group, "text": "", "poster": ""}
                    self.state.data["next_id"] += 1
                    added.append(current)
                elif current is not None:
                    current["text"] = (current["text"] + "\n" + line).strip("\n")
                elif line.strip() and not added and not group:
                    group = line.strip()
                elif line.strip():
                    problems.append(f"Рядок без дати пропущено: {line.strip()}")
            for event in added:  # a tour poster serves every date of the tour
                event["poster"] = poster
            self.events.extend(added)
            self.events.sort(key=lambda e: e["date"])
            if added:
                self._save()
        lines = [f"Додала: {self.describe(e, today)}" for e in added]
        if not added and not problems:
            problems.append(HELP_EVENT)
        return "\n".join(lines + problems)

    def set_poster(self, event_id: int, poster: str, today: date) -> str:
        with self.lock:
            event = self.find(event_id)
            if not event:
                return f"Події №{event_id} немає. Список: /events"
            event["poster"] = poster
            self._save()
            return f"Афішу додала: {self.describe(event, today)}"

    def delete(self, event_id: int, today: date) -> str:
        with self.lock:
            event = self.find(event_id)
            if not event:
                return f"Події №{event_id} немає. Список: /events"
            self.events.remove(event)
            self._save()
            return f"Видалила: {self.describe(event, today)}"

    def listing(self, today: date) -> str:
        with self.lock:
            if not self.events:
                return "Подій поки немає. Додай: /event 14.03.2027 Концерт у Варшаві"
            return "\n".join(self.describe(e, today) for e in self.events)

    def find(self, event_id: int) -> Optional[dict]:
        return next((e for e in self.events if e["id"] == event_id), None)

    @staticmethod
    def describe(event: dict, today: date) -> str:
        day = date.fromisoformat(event["date"])
        poster = " 🖼" if event.get("poster") else ""
        return f"№{event['id']} {show_date(day, today)} {full_title(event)}{poster}"

    # --- the board ------------------------------------------------------------------

    def board(self, today: date) -> str:
        """Three parts: the next few days, birthdays, then all concerts with tours grouped."""
        board_cfg = self.cfg.get("board") or {}
        events = [e for e in self.events if e["date"] >= today.isoformat()]
        birthdays = []  # (day, name for the birthdays list, title for "soon")
        for birthday in self.cfg.get("birthdays") or []:
            day = next_birthday(birthday["date"], today)
            if day:
                birthdays.append((day, birthday.get("name") or birthday["title"], birthday["title"]))
        birthdays.sort()
        def left(day: date) -> str:
            # Monospace makes the countdowns stand out as one column of numbers.
            days = (day - today).days
            return f"<code>{'сьогодні' if days == 0 else 'завтра' if days == 1 else f'{days} дн.'}</code>"

        def line(day: date, title: str) -> str:
            return f"• {show_date(day, today)} — {escape(title)} ({left(day)})"

        sections = []
        if board_cfg.get("header"):
            sections.append([board_cfg["header"].strip()])  # HTML allowed
        horizon = today + timedelta(days=board_cfg.get("nearest_days", 7))
        nearest = sorted(
            [(date.fromisoformat(e["date"]), full_title(e)) for e in events]
            + [(day, title) for day, _, title in birthdays],
            key=lambda item: item[0],
        )
        nearest = [i for i in nearest if i[0] <= horizon][: board_cfg.get("nearest_max", 3)]
        if nearest:
            sections.append([bold(board_cfg.get("nearest_title", "Скоро"))]
                            + [line(*i) for i in nearest])
        if birthdays:
            sections.append([bold(board_cfg.get("birthdays_title", "Дні народження"))] + [
                f"• {escape(name)} ({show_date(day, today)}) — {left(day)}" for day, name, _ in birthdays
            ])

        # A tour is one block under its name; a single concert is a block of its own.
        blocks: dict[str, list[dict]] = {}
        for event in events:
            blocks.setdefault(event.get("group") or f"#{event['id']}", []).append(event)
        concerts = [bold(board_cfg.get("concerts_title", "Концерти"))]
        after_tour = False
        for key, block in sorted(blocks.items(), key=lambda kv: kv[1][0]["date"]):
            if key.startswith("#"):
                if after_tour:
                    concerts.append("")  # or it would read as the tour's last date
                concerts.append(line(date.fromisoformat(block[0]["date"]), block[0]["title"]))
                after_tour = False
            else:
                concerts += ["", bold(key)]
                concerts += [line(date.fromisoformat(e["date"]), e["title"]) for e in block]
                after_tour = True
        if events:
            sections.append(concerts)

        if not sections:
            sections.append(["Поки нічого не заплановано."])
        if board_cfg.get("footer"):
            sections.append([board_cfg["footer"].strip()])  # HTML allowed, for links
        return "\n\n".join("\n".join(section) for section in sections)

    def set_board(self, message_id: Optional[int]) -> None:
        with self.lock:
            self.state.data["board_id"] = message_id
            self.board_text = ""
            self._save()

    def update_board(self, telegram: Telegram, today: date) -> Optional[str]:
        """Edits the board if its text changed. Returns an error text, or None."""
        with self.lock:
            board_id = self.state.data.get("board_id")
            text = self.board(today)
            if not board_id or text == self.board_text:
                return None
            try:
                telegram._call("editMessageText", {
                    "chat_id": telegram.chat_id,
                    "message_id": board_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "link_preview_options": json.dumps({"is_disabled": True}),
                })
            except TelegramError as exc:
                if "not modified" not in str(exc):
                    return str(exc)
            self.board_text = text
            return None

    # --- the daily round ------------------------------------------------------------

    def tick(self, telegram: Telegram, now: Optional[datetime] = None) -> None:
        now = (now or datetime.now(KYIV)).astimezone(KYIV)
        today = now.date()
        error = self.update_board(telegram, today)
        if error and error != getattr(self, "_last_error", None):
            telegram.alert_admin(f"⚠️ Не вдалось оновити дошку: {error}")
        self._last_error = error
        if now.hour < POST_HOUR:
            return
        with self.lock:
            self._day_posts(telegram, today)
            self._reminders(telegram, today)
            kept = [e for e in self.events if e["date"] >= today.isoformat()]
            if len(kept) != len(self.events):
                self.state.data["events"] = kept
                self._save()

    def _once(self, key: str) -> bool:
        """True the first time a key is seen; remembers it."""
        if key in self.state.data["done"]:
            return False
        self.state.data["done"].append(key)
        self._save()
        return True

    def _day_posts(self, telegram: Telegram, today: date) -> None:
        template = (self.cfg.get("board") or {}).get("day_post", "Сьогодні: {title}")
        for event in self.events:
            if event["date"] != today.isoformat() or f"post:{event['id']}" in self.state.data["done"]:
                continue
            if not event.get("poster") and not event.get("text"):
                continue  # nothing to show; the admin was reminded yesterday
            parts = [f"<b>{escape(template.format(title=full_title(event)))}</b>"]
            if event.get("text"):
                parts.append(escape(event["text"]))
            parts.append(escape(telegram.chat_id))
            caption = "\n\n".join(parts)
            try:
                if event.get("poster"):
                    telegram._call("sendPhoto", {"chat_id": telegram.chat_id, "photo": event["poster"],
                                                 "caption": caption, "parse_mode": "HTML"})
                else:
                    telegram._send_text(caption)
            except TelegramError as exc:
                telegram.alert_admin(f"⚠️ Не вдалось опублікувати пост про «{event['title']}»: {exc}")
            self._once(f"post:{event['id']}")

        for album in self.albums:
            day, years = next_anniversary(album["date"], today)
            key = f"album:{album['id']}:{day.year}"
            if day != today or years < 1 or key in self.state.data["done"]:
                continue
            try:
                send_album_post(telegram, album, years, telegram.chat_id)
            except TelegramError as exc:
                telegram.alert_admin(f"⚠️ Не вдалось опублікувати річницю «{album['title']}»: {exc}")
            self._once(key)

    def _reminders(self, telegram: Telegram, today: date) -> None:
        days_before = (self.cfg.get("board") or {}).get("birthday_reminder_days", 2)
        for birthday in self.cfg.get("birthdays") or []:
            day = next_birthday(birthday["date"], today)
            if day and (day - today).days == days_before and self._once(f"bd:{birthday['date']}:{day.year}"):
                telegram.alert_admin(
                    f"{countdown(day, today).capitalize()} ({day:%d.%m}) – {birthday['title']}. "
                    "Час підготувати фото!"
                )
        tomorrow = (today + timedelta(days=1)).isoformat()
        for event in self.events:
            if event["date"] == tomorrow and not event.get("poster") and self._once(f"poster:{event['id']}"):
                telegram.alert_admin(
                    f"Завтра {event['title']}, а афіші немає, тож поста в день події не буде.\n"
                    f"Щоб був: надішли фото з підписом /poster {event['id']}"
                )


HELP_EVENT = (
    "Як додати подію:\n"
    "/event 14.03.2027 Концерт у Варшаві\n"
    "Можна прикріпити фото афіші до цього ж повідомлення. Рядки під подією – текст поста в день події.\n\n"
    "Тур: перший рядок – назва туру, далі кожен концерт з нового рядка, кожен починається з дати."
)

HELP = (
    "Дати\n"
    "/event 14.03.2027 Назва – додати подію (можна з фото афіші)\n"
    "/events – список подій з номерами\n"
    "/poster 3 + фото – додати афішу до події №3 (можна 1-12)\n"
    "/del 3 – видалити подію №3 (можна 1-12 або 1, 4, 7)\n"
    "/board – оновити дошку зараз\n"
    "/board https://t.me/канал/123 – який пост каналу вважати дошкою\n\n"
    "Альбоми\n"
    "/album 14.03.2014 NACHT – додати альбом (можна з фото обкладинки); у річницю буде пост\n"
    "/albums – список альбомів з номерами (🖼 – є обкладинка, 📝 – є опис)\n"
    "/albumtext 2 текст – опис альбому №2 для поста в річницю (можна в кілька рядків)\n"
    "/cover 2 + фото – обкладинка альбому №2 (можна кілька фото альбомом)\n"
    "/albumpreview 2 – показати мені, як виглядатиме пост у річницю\n"
    "/delalbum 2 – видалити альбом №2"
)

HELP_ALBUM = (
    "Як додати альбом: /album 14.03.2014 NACHT\n"
    "Дата виходу повністю, з роком. Можна прикріпити фото обкладинки, "
    "а рядки під першим стануть текстом поста в річницю."
)


def handle_command(events: Events, telegram: Telegram, text: str, photo: str,
                   photos: Optional[list[str]] = None) -> Optional[str]:
    """Returns the reply, or None when the text isn't an events command.

    `photos` are all pictures of the message (an album), `photo` the first one.
    """
    command, _, args = text.strip().partition(" ")
    if "\n" in command:
        command, _, rest = command.partition("\n")
        args = rest + (" " + args if args else "")
    command = command.split("@")[0].lower()
    today = datetime.now(KYIV).date()

    if command == "/event":
        reply = events.add(args, photo, today)
    elif command == "/events":
        return events.listing(today)
    elif command == "/album":
        reply = events.add_album(args, photo, photos)
    elif command == "/albums":
        return events.album_listing()
    elif command == "/albumpreview":
        number = args.strip()
        if not number.isdigit():
            return "Напиши номер альбому: /albumpreview 1. Список: /albums"
        return events.preview_album(telegram, int(number), today)
    elif command in ("/albumtext", "/cover"):
        match = re.match(r"(\d+)\s*(.*)", args.strip(), re.DOTALL)  # the text may start on the next line
        if not match:
            return f"Напиши номер альбому: {command} 2. Список: /albums"
        if command == "/cover":
            if not photo:
                return "Надішли фото обкладинки з підписом /cover номер"
            return events.update_album(int(match.group(1)), cover=photo, photos=photos)
        return events.update_album(int(match.group(1)), text=match.group(2))
    elif command == "/delalbum":
        numbers = parse_numbers(args)
        if not numbers:
            return "Напиши номер альбому: /delalbum 2. Список: /albums"
        reply = "\n".join(events.delete_album(n) for n in numbers)
    elif command in ("/poster", "/del"):
        numbers = parse_numbers(args)
        if not numbers:
            return f"Напиши номер події, наприклад {command} 3 (або 1-12). Список: /events"
        if command == "/poster":
            if not photo:
                return "Надішли фото афіші з підписом /poster номер"
            reply = "\n".join(events.set_poster(n, photo, today) for n in numbers)
        else:
            reply = "\n".join(events.delete(n, today) for n in numbers)
    elif command == "/board":
        if args.strip():
            message_id = message_id_from(args)
            if not message_id:
                return "Надішли посилання на пост каналу: /board https://t.me/канал/123"
            events.set_board(message_id)
        error = events.update_board(telegram, today)
        if error:
            return f"Не вдалось оновити дошку: {error}"
        board_id = events.state.data.get("board_id")
        return f"Дошка оновлена (пост {board_id})." if board_id else (
            "Дошку ще не вибрано: /board https://t.me/канал/123")
    else:
        return None

    error = events.update_board(telegram, today)
    return reply + (f"\n⚠️ Дошку не оновила: {error}" if error else "")
