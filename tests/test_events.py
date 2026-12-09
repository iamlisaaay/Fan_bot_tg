from datetime import date, datetime

import pytest

from bot import events as ev
from bot.enrich import KYIV, SEOUL, kyiv_time, mentions_anyone, tags_for
from bot.events import Events, countdown, handle_command, message_id_from, next_birthday, parse_date
from bot.telegram import Telegram, TelegramError

CFG = {
    "channel": {"chat_id": "@c"},
    "accounts": [
        {"name": "Madmans Esprit", "tag": "MadmansEsprit", "x": "MadmansEsprit"},
        {"name": "Somyul", "tag": "Somyul", "x": "somyulofficial", "aliases": ["Сомюль"]},
        {"name": "Geon", "tag": "Geon"},
        {"name": "KILLING DAZE Management", "x": "killingdazemgmt", "only_mentions": True},
    ],
    "birthdays": [{"title": "ДН Сомюля", "date": "17.02"}],
    "board": {"title": "Дати"},
}


class FakeTelegram(Telegram):
    def __init__(self):
        super().__init__("token", "@c", "111")
        self.calls = []
        self.fail = None

    def _call(self, method, data, files=None):
        if self.fail and self.fail[0] == method:
            raise TelegramError(400, self.fail[1])
        self.calls.append((method, data))
        return {"message_id": 1}

    def named(self, method):
        return [d for m, d in self.calls if m == method]


@pytest.fixture
def store(tmp_path):
    return Events(tmp_path / "events.json", CFG)


# --- hashtags and mentions -----------------------------------------------------------

def test_tags_author_and_mentions():
    assert tags_for(CFG, "Somyul can't wait", "KILLING DAZE Management") == ["Somyul"]
    assert tags_for(CFG, "with @MadmansEsprit and Сомюль", "Geon") == ["MadmansEsprit", "Somyul", "Geon"]
    assert tags_for(CFG, "Geonwoo is not Geon's band", "") == ["Geon"]  # whole words only
    assert tags_for(CFG, "Geonwoo", "") == []


def test_only_mentions():
    kd = "KILLING DAZE Management"
    assert mentions_anyone(CFG, "Message in: Somyul / Madmans Esprit (@somyulofficial)", kd)
    assert not mentions_anyone(CFG, "Another band's tour starts!", kd)


# --- KST -----------------------------------------------------------------------------

def test_kst_winter_and_summer():
    winter = datetime(2026, 12, 9, 12, tzinfo=SEOUL)
    summer = datetime(2026, 7, 1, 12, tzinfo=SEOUL)
    assert kyiv_time("Live at 8PM KST!", winter) == "Live at 8PM KST (13:00 за Києвом)!"
    assert kyiv_time("Live at 8PM KST!", summer) == "Live at 8PM KST (14:00 за Києвом)!"
    assert kyiv_time("Start 20:30 (KST)", winter) == "Start 20:30 (KST) (13:30 за Києвом)"
    assert kyiv_time("at 2 a.m. KST", winter) == "at 2 a.m. KST (19:00 за Києвом, напередодні)"
    assert kyiv_time("at 12AM KST", winter) == "at 12AM KST (17:00 за Києвом, напередодні)"


def test_kst_leaves_other_text():
    assert kyiv_time("no times here") == "no times here"
    assert kyiv_time("KST only") == "KST only"
    done = "8PM KST (13:00 за Києвом)"
    assert kyiv_time(done) == done


# --- dates ---------------------------------------------------------------------------

def test_parse_date():
    today = date(2026, 12, 9)
    assert parse_date("14.03.2027", today) == date(2027, 3, 14)
    assert parse_date("14.03.27", today) == date(2027, 3, 14)
    assert parse_date("14.03", today) == date(2027, 3, 14)
    assert parse_date("20.12", today) == date(2026, 12, 20)
    assert parse_date("31.02", today) is None


def test_countdown_and_birthday():
    today = date(2026, 12, 9)
    assert countdown(today, today) == "сьогодні"
    assert countdown(date(2026, 12, 10), today) == "завтра"
    assert countdown(date(2026, 12, 11), today) == "через 2 дні"
    assert countdown(date(2026, 12, 30), today) == "через 21 день"
    assert countdown(date(2026, 12, 21), today) == "через 12 днів"
    assert next_birthday("17.02", today) == date(2027, 2, 17)
    assert next_birthday("09.12", today) == today


def test_message_id_from():
    assert message_id_from("https://t.me/madmans_esprit_news/123") == 123
    assert message_id_from("t.me/madmans_esprit_news/45/") == 45
    assert message_id_from("77") == 77
    assert message_id_from("hello") is None


# --- commands and board --------------------------------------------------------------

def test_add_events_and_board(store):
    today = date(2026, 12, 9)
    reply = store.add("20.12.2026 Варшава\nПриходьте!\n21.12.2026 Берлін", "", today)
    assert "№1" in reply and "№2" in reply
    assert store.events[0]["text"] == "Приходьте!"
    board = store.board(today)
    assert board.splitlines()[0] == "<b>Дні народження</b>"  # nothing within a week
    assert "• 20.12 — Варшава (<code>11 дн.</code>)" in board
    assert "• ДН Сомюля (17.02) — <code>70 дн.</code>" in board  # no name: the title is used
    assert board.index("Сомюля") < board.index("<b>Концерти</b>") < board.index("Варшава") < board.index("Берлін")


def test_board_sections_and_tours(tmp_path):
    cfg = {**CFG, "birthdays": [{"name": "Сомюль", "title": "ДН Сомюля", "date": "17.02"}]}
    store = Events(tmp_path / "events.json", cfg)
    today = date(2026, 12, 9)
    store.add("02.01.2027 Severance у Сеулі", "", today)
    store.add("Європейський тур 2027\n25.01.2027 Гельсінкі\n27.01.2027 Лондон", "p", today)
    store.add("11.12.2026 A\n12.12.2026 B\n13.12.2026 C\n14.12.2026 D\n30.12.2026 E", "", today)
    assert store.find(2)["group"] == "Європейський тур 2027" and store.find(2)["poster"] == "p"
    assert store.find(1)["group"] == ""

    board = store.board(today)
    nearest, birthdays, concerts = board.split("\n\n", 2)
    assert nearest.splitlines() == [
        "<b>Скоро</b>",
        "• 11.12 — A (<code>2 дн.</code>)", "• 12.12 — B (<code>3 дн.</code>)", "• 13.12 — C (<code>4 дн.</code>)",
    ]
    assert birthdays.splitlines() == ["<b>Дні народження</b>", "• Сомюль (17.02) — <code>70 дн.</code>"]
    lines = concerts.splitlines()
    assert lines[0] == "<b>Концерти</b>"
    assert lines.index("• 02.01 — Severance у Сеулі (<code>24 дн.</code>)") < lines.index("<b>Європейський тур 2027</b>")
    assert lines[lines.index("<b>Європейський тур 2027</b>") + 1] == "• 25.01 — Гельсінкі (<code>47 дн.</code>)"
    # Inside "soon", a tour date carries its tour's name, and a birthday its title.
    soon = store.board(date(2027, 2, 13)).split("\n\n")[0]
    assert soon.splitlines()[1:] == ["• 17.02 — ДН Сомюля (<code>4 дн.</code>)"]
    tour_week = store.board(date(2027, 1, 24)).split("\n\n")[0]
    assert "• 25.01 — Європейський тур 2027 – Гельсінкі (<code>завтра</code>)" in tour_week


def test_parse_numbers():
    from bot.events import parse_numbers
    assert parse_numbers("3") == [3]
    assert parse_numbers("1-4") == [1, 2, 3, 4]
    assert parse_numbers("1, 4 №7") == [1, 4, 7]
    assert parse_numbers("abc") == [] and parse_numbers("") == [] and parse_numbers("2-x") == []


def test_poster_goes_to_every_event_of_the_message(store):
    today = date(2026, 12, 9)
    store.add("20.12 A\n21.12 B", "file1", today)
    store.add("22.12 C", "file2", today)
    assert [e["poster"] for e in store.events] == ["file1", "file1", "file2"]
    store.set_poster(1, "file3", today)
    assert store.find(1)["poster"] == "file3"


def test_bad_lines(store):
    today = date(2026, 12, 9)
    reply = store.add("31.02 Нема такого дня\n20.12\nпросто текст", "", today)
    assert "Не розумію дату: 31.02" in reply and "Немає назви" in reply
    assert store.events == []


def test_commands(store, monkeypatch):
    tg = FakeTelegram()
    assert handle_command(store, tg, "/start", "") is None
    assert "Додала" in handle_command(store, tg, "/event 20.12.2030 Варшава", "")
    assert "№1" in handle_command(store, tg, "/events", "")
    assert "Надішли фото" in handle_command(store, tg, "/poster 1", "")
    assert "Афішу додала" in handle_command(store, tg, "/poster 1", "photo")
    assert "Видалила" in handle_command(store, tg, "/del 1", "")
    assert tg.named("editMessageText") == []  # no board chosen yet

    assert "Дошка оновлена (пост 55)" in handle_command(store, tg, "/board https://t.me/c/55", "")
    assert tg.named("editMessageText")[-1]["message_id"] == 55
    # The event command's own line break: "/event\n20.12 ..."
    assert "Додала" in handle_command(store, tg, "/event\n20.12.2030 Берлін", "")


def test_board_edits_only_when_changed(store):
    tg = FakeTelegram()
    store.set_board(5)
    today = date(2026, 12, 9)
    store.update_board(tg, today)
    store.update_board(tg, today)
    assert len(tg.named("editMessageText")) == 1
    store.update_board(tg, date(2026, 12, 10))
    assert len(tg.named("editMessageText")) == 2


def test_board_error_is_reported_once(store):
    tg = FakeTelegram()
    tg.fail = ("editMessageText", "message can't be edited")
    store.set_board(5)
    now = datetime(2026, 12, 9, 8, tzinfo=KYIV)
    store.tick(tg, now)
    store.tick(tg, now)
    alerts = [d for d in tg.named("sendMessage") if d["chat_id"] == "111"]
    assert len(alerts) == 1 and "дошку" in alerts[0]["text"]


def test_day_post_reminders_and_cleanup(store):
    tg = FakeTelegram()
    store.add("10.12.2026 Варшава\nСьогодні граємо!", "poster", date(2026, 12, 9))
    store.add("11.12.2026 Берлін", "", date(2026, 12, 9))

    # Day before Berlin, 8:00: too early for anything.
    store.tick(tg, datetime(2026, 12, 10, 8, tzinfo=KYIV))
    assert tg.named("sendPhoto") == []

    store.tick(tg, datetime(2026, 12, 10, 10, tzinfo=KYIV))
    store.tick(tg, datetime(2026, 12, 10, 11, tzinfo=KYIV))
    photos = tg.named("sendPhoto")
    assert len(photos) == 1 and photos[0]["photo"] == "poster"
    assert "Сьогодні: Варшава" in photos[0]["caption"] and "Сьогодні граємо!" in photos[0]["caption"]
    reminders = [d["text"] for d in tg.named("sendMessage") if d["chat_id"] == "111"]
    assert len(reminders) == 1 and "/poster 2" in reminders[0]

    # Berlin's day without a poster or text: no empty post; Warsaw is gone from the list.
    store.tick(tg, datetime(2026, 12, 11, 10, tzinfo=KYIV))
    assert len(tg.named("sendPhoto")) == 1
    assert [e["title"] for e in store.events] == ["Берлін"]


def test_birthday_reminder_once_a_year(store):
    tg = FakeTelegram()
    for hour in (10, 12):
        store.tick(tg, datetime(2027, 2, 15, hour, tzinfo=KYIV))
    texts = [d["text"] for d in tg.named("sendMessage") if d["chat_id"] == "111"]
    assert len(texts) == 1 and "ДН Сомюля" in texts[0] and "17.02" in texts[0]


def test_state_survives_restart(tmp_path):
    first = Events(tmp_path / "events.json", CFG)
    first.add("20.12.2030 Варшава", "", date(2026, 12, 9))
    first.set_board(9)
    again = Events(tmp_path / "events.json", CFG)
    assert again.events[0]["title"] == "Варшава" and again.state.data["board_id"] == 9


def test_board_header(tmp_path):
    cfg = {**CFG, "board": {"header": "<b>Важливі дати</b>\nВсе за київським часом"}}
    board = Events(tmp_path / "e.json", cfg).board(date(2026, 12, 9))
    assert board.startswith("<b>Важливі дати</b>\nВсе за київським часом\n\n<b>Дні народження</b>")
