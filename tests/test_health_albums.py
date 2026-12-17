from datetime import date, datetime

import pytest

from bot import translate as tr_mod
from bot.events import Events, handle_command, next_anniversary
from bot.health import Health
from tests.test_events import CFG, KYIV, FakeTelegram


@pytest.fixture(autouse=True)
def deepl_fine(monkeypatch):
    # Other tests run translate(), which may leave a DeepL problem behind.
    monkeypatch.setattr(tr_mod, "deepl_problem", "")


def admin(tg):
    return [d["text"] for d in tg.named("sendMessage") if d["chat_id"] == "111"]


# --- health ----------------------------------------------------------------------------

def test_platform_failing_and_recovering():
    tg, health = FakeTelegram(), Health({})
    for ok in (False, False):
        health.round(tg, "X", ok)
    assert admin(tg) == []
    health.round(tg, "X", False)
    health.round(tg, "X", False)
    assert len(admin(tg)) == 1 and "X: 3 перевірки поспіль" in admin(tg)[0]
    health.round(tg, "X", True)
    assert "X знову працює" in admin(tg)[-1]
    health.round(tg, "YouTube", False)
    health.round(tg, "YouTube", True)  # one failure: nothing to say
    assert len(admin(tg)) == 2


def test_deepl_problem_reported_once(monkeypatch):
    tg, health = FakeTelegram(), Health({})
    now = 1_000_000.0
    monkeypatch.setattr(tr_mod, "deepl_problem", "the monthly free allowance is used up")
    health.check(tg, now, now)
    health.check(tg, now, now)
    assert len(admin(tg)) == 1 and "DeepL" in admin(tg)[0]
    monkeypatch.setattr(tr_mod, "deepl_problem", "")
    health.check(tg, now, now)
    assert "DeepL знову" in admin(tg)[-1]


def test_deepl_problem_recorded_only_with_a_key(monkeypatch):
    def failing(text, target):
        raise tr_mod.TranslationError("DeepL: 456 quota")
    monkeypatch.setattr(tr_mod, "deepl", failing)
    monkeypatch.setattr(tr_mod, "google", lambda text, target: tr_mod.Translation("ok", "", "en"))
    monkeypatch.setattr(tr_mod, "deepl_problem", "")
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)
    tr_mod.translate("hello", {})
    assert tr_mod.deepl_problem == ""
    monkeypatch.setenv("DEEPL_API_KEY", "k:fx")
    tr_mod.translate("hello", {})
    assert tr_mod.deepl_problem == "456 quota"


def test_silence():
    tg, health = FakeTelegram(), Health({"health": {"silence_days": 7}})
    day = 86400
    health.check(tg, 0, 6 * day)
    assert admin(tg) == []
    health.check(tg, 0, 8 * day)
    health.check(tg, 0, 9 * day)
    assert len(admin(tg)) == 1 and "8 днів" in admin(tg)[0]
    health.check(tg, 9 * day, 9 * day)  # a post went out
    health.check(tg, 9 * day, 17 * day)
    assert len(admin(tg)) == 2


# --- albums ----------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    return Events(tmp_path / "events.json", CFG)


def test_next_anniversary():
    assert next_anniversary("2014-03-14", date(2026, 12, 9)) == (date(2027, 3, 14), 13)
    assert next_anniversary("2018-12-09", date(2026, 12, 9)) == (date(2026, 12, 9), 8)


def test_album_commands(store):
    tg = FakeTelegram()
    assert "Додала: №1 14.03.2014 NACHT" in handle_command(store, tg, "/album 14.03.2014 NACHT", "")
    assert "Як додати" in handle_command(store, tg, "/album 14.03 NACHT", "")  # no year
    assert "Як додати" in handle_command(store, tg, "/album 14.03.2014", "")  # no title
    assert "Не розумію" in handle_command(store, tg, "/album 31.02.2014 X", "")
    handle_command(store, tg, "/album 10.12.2018 무의식의 의식화\nТекст річниці", "cover")
    assert "№2" in handle_command(store, tg, "/albums", "")
    assert store.albums[0]["title"] == "NACHT" and store.albums[1]["cover"] == "cover"
    assert "Опис оновила" in handle_command(store, tg, "/albumtext 1\nПерший альбом.\nДругий рядок", "")
    assert store.albums[0]["text"] == "Перший альбом.\nДругий рядок"
    assert "Надішли фото" in handle_command(store, tg, "/cover 1", "")
    assert "Обкладинку додала" in handle_command(store, tg, "/cover 1", "pic")
    assert store.albums[0]["cover"] == "pic" and "🖼 📝" in handle_command(store, tg, "/albums", "")
    assert "немає" in handle_command(store, tg, "/albumtext 9 x", "")
    assert "Видалила" in handle_command(store, tg, "/delalbum 1", "")
    assert [a["id"] for a in store.albums] == [2]


def test_albums_stay_off_the_board(store):
    store.add_album("10.12.2018 Second", "")
    assert "Second" not in store.board(date(2026, 12, 9))


def test_anniversary_post(store):
    tg = FakeTelegram()
    store.add_album("10.12.2018 Album\nВітаємо!", "cover")
    store.add_album("10.12.2026 Brand new", "")  # released today: no anniversary yet
    store.tick(tg, datetime(2026, 12, 10, 9, tzinfo=KYIV))
    assert tg.named("sendPhoto") == []
    store.tick(tg, datetime(2026, 12, 10, 10, tzinfo=KYIV))
    store.tick(tg, datetime(2026, 12, 10, 12, tzinfo=KYIV))
    photos = tg.named("sendPhoto")
    assert len(photos) == 1 and photos[0]["photo"] == "cover"
    assert "8 років тому вийшов альбом Album" in photos[0]["caption"] and "Вітаємо!" in photos[0]["caption"]
    assert store.albums  # albums stay for next year
    store.tick(tg, datetime(2027, 12, 10, 10, tzinfo=KYIV))
    assert "9 років тому" in tg.named("sendPhoto")[-1]["caption"]


def test_album_with_several_photos_and_preview(store):
    import json as _json
    tg = FakeTelegram()
    reply = handle_command(store, tg, "/album 30.03.2026 Dandelion\nОпис", "a", ["a", "b", "c"])
    assert "🖼×3 📝" in reply
    assert "Так вийде пост 30.03.2027" in handle_command(store, tg, "/albumpreview 1", "")
    group = tg.named("sendMediaGroup")[0]
    media = _json.loads(group["media"])
    assert group["chat_id"] == "111" and [m["media"] for m in media] == ["a", "b", "c"]
    assert media[0]["caption"].startswith("<b>1 рік тому вийшов альбом Dandelion</b>") and "caption" not in media[1]
    assert "немає" in handle_command(store, tg, "/albumpreview 9", "")

    assert "Обкладинку додала" in handle_command(store, tg, "/cover 1", "z", ["z"])
    handle_command(store, tg, "/albumpreview 1", "")
    assert tg.named("sendPhoto")[-1]["photo"] == "z" and tg.named("sendPhoto")[-1]["chat_id"] == "111"

    store.tick(tg, datetime(2027, 3, 30, 10, tzinfo=KYIV))
    assert tg.named("sendPhoto")[-1]["chat_id"] == "@c"


def test_old_albums_without_photo_list_still_work(store):
    tg = FakeTelegram()
    store.albums.append({"id": 5, "date": "2018-10-01", "title": "Old", "text": "", "cover": "pic"})
    handle_command(store, tg, "/albumpreview 5", "")
    assert tg.named("sendPhoto")[-1]["photo"] == "pic"
