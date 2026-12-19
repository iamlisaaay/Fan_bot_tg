import json
from datetime import datetime

import pytest

from bot.compose import Composer
from bot.plans import KYIV, Plans

from .test_events import CFG, FakeTelegram

ADMIN = 111


def at(*args):
    return datetime(*args, tzinfo=KYIV)


@pytest.fixture
def plans(tmp_path):
    return Plans(tmp_path / "plans.json", CFG)


def test_one_off_post_goes_out_once_at_its_time(plans):
    tg = FakeTelegram()
    now = at(2027, 1, 20, 12)
    reply = plans.handle(tg, "/plan 25.01.2027 18:00\nТур почався!", [], now)
    assert reply.startswith("Додала: №1 пост, 25.01.2027 о 18:00: Тур почався!")
    plans.tick(tg, at(2027, 1, 25, 17, 59))
    assert not tg.calls
    plans.tick(tg, at(2027, 1, 25, 18, 10))
    plans.tick(tg, at(2027, 1, 25, 18, 20))
    sent = tg.named("sendMessage")
    assert len(sent) == 1 and sent[0]["chat_id"] == "@c"
    assert sent[0]["text"] == "Тур почався!\n\n@c"


def test_one_off_errors(plans):
    tg = FakeTelegram()
    now = at(2027, 1, 20, 12)
    assert "минула" in plans.handle(tg, "/plan 01.01.2027\nтекст", [], now)
    assert "Напиши дату" in plans.handle(tg, "/plan завтра\nтекст", [], now)
    assert "А що публікувати" in plans.handle(tg, "/plan 25.01.2027", [], now)
    assert "Задовго" in plans.handle(tg, "/plan 25.01.2027\n" + "а" * 1100, [("photo", "p")], now)
    assert plans.handle(tg, "/event 25.01 x", [], now) is None


def test_history_every_year_with_photos(plans):
    tg = FakeTelegram()
    now = at(2026, 12, 19, 12)
    reply = plans.handle(tg, "/history 12.02.2026\nВийшов кліп на «Dandelion»", [("photo", "a"), ("photo", "b")], now)
    assert "щороку 12.02, найближче 12.02.2027 (1 рік)" in reply and "🖼×2" in reply
    plans.tick(tg, at(2027, 2, 12, 9))
    assert not tg.calls
    plans.tick(tg, at(2027, 2, 12, 10))
    plans.tick(tg, at(2027, 2, 12, 11))
    media = json.loads(tg.named("sendMediaGroup")[0]["media"])
    assert len(tg.named("sendMediaGroup")) == 1 and [m["media"] for m in media] == ["a", "b"]
    assert media[0]["caption"].startswith("<b>Цей день в історії: 1 рік тому</b>\n\nВийшов кліп на «Dandelion»")
    plans.tick(tg, at(2028, 2, 12, 10))
    caption = json.loads(tg.named("sendMediaGroup")[1]["media"])[0]["caption"]
    assert caption.startswith("<b>Цей день в історії: 2 роки тому</b>")
    assert "вже була" in plans.handle(tg, "/history 01.01.2030\nx", [], now)


def test_facts_one_a_week_each_once(plans):
    tg = FakeTelegram()
    now = at(2026, 12, 19, 13)  # Saturday, after the fact hour
    plans.handle(tg, "/fact Сомюль грав у першій групі", [], now)
    plans.handle(tg, "/fact\nДругий факт", [("photo", "p")], now)
    listing = plans.handle(tg, "/plans", [], now)
    assert "№1 факт, 26.12.2026 о 12:00" in listing and "№2 факт, 02.01.2027" in listing
    plans.tick(tg, at(2026, 12, 26, 11))
    assert not tg.calls
    plans.tick(tg, at(2026, 12, 26, 12))
    plans.tick(tg, at(2026, 12, 26, 15))
    assert tg.named("sendMessage")[0]["text"] == "<b>Цікавий факт</b>\n\nСомюль грав у першій групі\n\n#Somyul\n\n@c"
    assert not tg.named("sendPhoto")
    assert "№2 факт, 02.01.2027" in plans.handle(tg, "/plans", [], at(2026, 12, 26, 16))
    plans.tick(tg, at(2027, 1, 2, 12))
    assert tg.named("sendPhoto")[0]["photo"] == "p"
    plans.tick(tg, at(2027, 1, 9, 12))
    assert len(tg.calls) == 2  # nothing left, nothing repeated
    assert "вже вийшов" in plans.handle(tg, "/plans", [], at(2027, 1, 9, 13))


def test_editing(plans):
    tg = FakeTelegram()
    now = at(2027, 1, 20, 12)
    plans.handle(tg, "/plan 25.01.2027\nСтарий", [], now)
    assert "Змінила" in plans.handle(tg, "/plantext 1\nНовий текст", [], now)
    assert "26.01.2027 о 19:00" in plans.handle(tg, "/plandate 1 26.01.2027 19:00", [], now)
    assert "🖼" in plans.handle(tg, "/planmedia 1", [("photo", "x")], now)
    assert "Так вийде пост: 26.01.2027 о 19:00" in plans.handle(tg, "/planpreview 1", [], now)
    preview = tg.named("sendPhoto")[0]
    assert preview["chat_id"] == "111" and preview["caption"] == "Новий текст\n\n@c"
    assert "🖼" not in plans.handle(tg, "/planmedia 1", [], now)
    assert "немає" in plans.handle(tg, "/plantext 9\nx", [], now)
    assert "Видалила" in plans.handle(tg, "/delplan 1", [], now)
    assert "немає" in plans.handle(tg, "/plans", [], now)


def test_state_survives_restart(tmp_path):
    tg = FakeTelegram()
    first = Plans(tmp_path / "plans.json", CFG)
    first.handle(tg, "/fact Факт", [], at(2026, 12, 19, 13))
    first.tick(tg, at(2026, 12, 26, 12))
    again = Plans(tmp_path / "plans.json", CFG)
    again.tick(tg, at(2026, 12, 26, 13))
    assert len(tg.calls) == 1 and again.items[0]["text"] == "Факт"


def test_composer_routes_plan_commands(tmp_path):
    tg = FakeTelegram()
    bot = Composer(tg, CFG, str(ADMIN), plans=Plans(tmp_path / "plans.json", CFG))
    bot.handle({"message": {"message_id": 1, "from": {"id": ADMIN}, "caption": "/fact Факт з фото",
                            "photo": [{"file_id": "small"}, {"file_id": "big"}]}})
    assert tg.named("sendMessage")[-1]["text"].startswith("Додала: №1 факт")
    assert bot.plans.items[0]["media"] == [("photo", "big")]
