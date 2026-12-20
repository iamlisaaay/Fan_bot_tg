import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from bot import archive as archive_mod
from bot import compose
from bot.archive import Archive, video_id
from bot.compose import Composer
from bot.telegram import Telegram
from bot.translate import Translation

KYIV = ZoneInfo("Europe/Kyiv")
ADMIN = 111
CFG = {
    "channel": {"chat_id": "@c"},
    "accounts": [
        {"name": "Madmans Esprit", "tag": "MadmansEsprit", "youtube": "@MadmansEsprit"},
        {"name": "Kyuho", "from": "Кюхо", "tag": "Kyuho"},
        {"name": "KILLING DAZE Management", "only_mentions": True},
    ],
}


class FakeTelegram(Telegram):
    def __init__(self):
        super().__init__("token", "@c", str(ADMIN))
        self.calls = []
        self.posts = []
        self.next_id = 100

    def _call(self, method, data, files=None):
        self.calls.append((method, data))
        self.next_id += 1
        if method == "sendMediaGroup":
            return [{"message_id": self.next_id} for _ in json.loads(data["media"])]
        return {"message_id": self.next_id}

    def send_post(self, rendered, media):
        self.posts.append((rendered, media))

    def named(self, method):
        return [d for m, d in self.calls if m == method]

    def admin_texts(self):
        return [d["text"] for d in self.named("sendMessage") if d["chat_id"] == str(ADMIN)]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(archive_mod, "translate", lambda text, cfg: Translation("переклад" if text else ""))
    monkeypatch.setattr(compose, "translate", lambda text, cfg: Translation())
    monkeypatch.setattr(archive_mod, "youtube_info", lambda vid: {
        "title": f"Video {vid}", "author_name": "Madmans Esprit",
        "author_url": "https://www.youtube.com/@MadmansEsprit",
    })
    monkeypatch.setattr(archive_mod, "youtube_date", lambda vid: "2020-05-09" if vid.startswith("A") else "")


@pytest.fixture
def bot(tmp_path):
    return Composer(FakeTelegram(), CFG, str(ADMIN), archive=Archive(tmp_path / "archive.json", CFG))


def msg(mid=1, **fields):
    return {"message": {"message_id": mid, "from": {"id": ADMIN}, **fields}}


def click(bot, data):
    bot.handle({"callback_query": {"id": "q", "from": {"id": ADMIN}, "data": data, "message": {"message_id": 9}}})


def at(hour, day=10):
    return datetime(2026, 12, day, hour, tzinfo=KYIV)


def test_video_id():
    assert video_id("https://youtu.be/QwGTmTjjDOA?si=x") == "QwGTmTjjDOA"
    assert video_id("https://www.youtube.com/watch?v=QwGTmTjjDOA&t=3") == "QwGTmTjjDOA"
    assert video_id("https://youtube.com/shorts/QwGTmTjjDOA") == "QwGTmTjjDOA"
    assert video_id("hello") is None


def test_links_are_queued(bot):
    bot.handle(msg(text="/archive\nhttps://youtu.be/AAAAAAAAAAA\nhttps://youtu.be/BBBBBBBBBBB\nhttps://youtu.be/AAAAAAAAAAA"))
    queue = bot.archive.queue
    assert [i["video"] for i in queue] == ["AAAAAAAAAAA", "BBBBBBBBBBB"]
    assert queue[0]["author"] == "Madmans Esprit" and queue[0]["ready"]
    assert "У черзі 2" in bot.telegram.admin_texts()[-1]


def test_manual_post_with_buttons(bot):
    bot.handle(msg(1, photo=[{"file_id": "a"}], media_group_id="g", caption="/archive\nOld post text"))
    bot.handle(msg(2, video={"file_id": "b"}, media_group_id="g"))
    bot.flush_albums()
    item = bot.archive.queue[0]
    assert item["media"] == [["photo", "a"], ["video", "b"]] and item["text"] == "Old post text"
    assert not item["ready"]
    buttons = json.loads(bot.telegram.named("sendMessage")[-1]["reply_markup"])["inline_keyboard"]
    assert [row[0]["text"] for row in buttons] == ["Madmans Esprit", "Kyuho", "Скасувати"]  # no management

    click(bot, buttons[1][0]["callback_data"])
    assert item["author"] == "Kyuho"
    platforms = json.loads(bot.telegram.named("editMessageText")[-1]["reply_markup"])["inline_keyboard"]
    assert [[b["text"] for b in row] for row in platforms] == [
        ["Instagram", "X", "YouTube"], ["TikTok", "Facebook"], ["Інше / не писати"]]
    click(bot, platforms[0][0]["callback_data"])  # Instagram
    assert item["ready"] and item["platform"] == "Instagram"
    # The preview went to the admin, not the channel.
    preview = bot.telegram.named("sendMediaGroup")[-1]
    assert preview["chat_id"] == str(ADMIN)
    caption = json.loads(preview["media"])[0]["caption"]
    assert "Архівний пост від Кюхо в Instagram" in caption and "переклад" in caption and "#Kyuho" in caption


def test_cancel_button(bot):
    bot.handle(msg(photo=[{"file_id": "a"}], caption="/archive"))
    click(bot, f"arc:x:{bot.archive.queue[0]['id']}")
    assert bot.archive.queue == []


def test_one_post_a_day_at_the_hour(bot):
    tg, arc = bot.telegram, bot.archive
    bot.handle(msg(text="/archive https://youtu.be/AAAAAAAAAAA\nhttps://youtu.be/BBBBBBBBBBB"))
    arc.tick(tg, at(18))
    assert tg.posts == []
    arc.tick(tg, at(19))
    arc.tick(tg, at(20))
    assert len(tg.posts) == 1
    rendered, media = tg.posts[0]
    assert "Архівне відео на акаунті Madmans Esprit в YouTube" in rendered.caption
    assert "Video AAAAAAAAAAA" in rendered.caption and "watch?v=AAAAAAAAAAA" in rendered.caption
    assert media[0].url.endswith("AAAAAAAAAAA/maxresdefault.jpg")
    assert any("лишився один" in t for t in tg.admin_texts())

    arc.tick(tg, at(19, day=11))
    assert len(tg.posts) == 2
    arc.tick(tg, at(19, day=12))
    assert any("Архів закінчився" in t for t in tg.admin_texts())
    count = len(tg.admin_texts())
    arc.tick(tg, at(19, day=13))
    assert len(tg.admin_texts()) == count  # said once


def test_unfinished_manual_post_waits(bot):
    tg, arc = bot.telegram, bot.archive
    bot.handle(msg(photo=[{"file_id": "a"}], caption="/archive"))
    arc.tick(tg, at(19))
    assert tg.named("sendPhoto") == [] and arc.queue  # no author yet: not published


def test_queue_and_unqueue(bot):
    bot.handle(msg(text="/archive https://youtu.be/AAAAAAAAAAA\nhttps://youtu.be/BBBBBBBBBBB"))
    bot.handle(msg(text="/queue"))
    assert "№1" in bot.telegram.admin_texts()[-1] and "№2" in bot.telegram.admin_texts()[-1]
    bot.handle(msg(text="/unqueue 1"))
    assert [i["id"] for i in bot.archive.queue] == [2]


def test_survives_restart(tmp_path):
    first = Archive(tmp_path / "a.json", CFG)
    first.add_links("https://youtu.be/AAAAAAAAAAA")
    assert Archive(tmp_path / "a.json", CFG).queue[0]["video"] == "AAAAAAAAAAA"


def test_dates(bot):
    from bot.archive import long_date, parse_full_date, split_date
    assert long_date("2019-03-14") == "14 березня 2019"
    assert parse_full_date("14.03.2019") == "2019-03-14" and parse_full_date("31.02.2019") is None
    assert parse_full_date("14.03") is None
    assert split_date("14.03.2019 first\nsecond") == ("2019-03-14", "first\nsecond")
    assert split_date("14.03.2019\ntext") == ("2019-03-14", "text")
    assert split_date("just text") == ("", "just text")


def test_youtube_date_under_headline(bot):
    tg, arc = bot.telegram, bot.archive
    bot.handle(msg(text="/archive https://youtu.be/AAAAAAAAAAA"))
    assert arc.queue[0]["date"] == "2020-05-09"
    arc.tick(tg, at(19))
    caption = tg.posts[0][0].caption
    assert caption.startswith("<b>Архівне відео на акаунті Madmans Esprit в YouTube</b>\n<i>9 травня 2020</i>\n\n")


def test_youtube_without_date(bot):
    bot.handle(msg(text="/archive https://youtu.be/BBBBBBBBBBB"))
    bot.archive.tick(bot.telegram, at(19))
    assert "<i>" not in bot.telegram.posts[0][0].caption.split("\n\n")[0]


def test_manual_date_and_date_command(bot):
    bot.handle(msg(1, photo=[{"file_id": "a"}], caption="/archive 14.03.2019\nOld text"))
    item = bot.archive.queue[0]
    assert item["date"] == "2019-03-14" and item["text"] == "Old text"
    bot.handle(msg(2, photo=[{"file_id": "b"}], caption="/archive\nNo date"))
    second = bot.archive.queue[1]
    assert second["date"] == ""
    bot.handle(msg(3, text=f"/date {second['id']} 01.02.2018"))
    assert second["date"] == "2018-02-01" and "Дату додала" in bot.telegram.admin_texts()[-1]
    bot.handle(msg(4, text=f"/date {second['id']} вчора"))
    assert "повністю" in bot.telegram.admin_texts()[-1]
    post, _ = bot.archive.build({**item, "author": "Kyuho", "platform": "Instagram"})
    assert post.subtitle == "14 березня 2019"
    post, _ = bot.archive.build({**item, "author": "Kyuho", "platform": "Facebook"})
    assert post.label.endswith("в Facebook")


def test_links_on_one_line_are_one_post(bot):
    archive, tg = bot.archive, bot.telegram
    bot.handle(msg(text="/archive https://youtu.be/AAAAAAAAAAA https://youtu.be/BBBBBBBBBBB\nhttps://youtu.be/CCCCCCCCCCC"))
    assert [archive_mod.videos_of(i) for i in archive.queue] == [["AAAAAAAAAAA", "BBBBBBBBBBB"], ["CCCCCCCCCCC"]]
    assert "2 відео одним постом" in tg.admin_texts()[-1]
    assert "Вже в черзі" in archive.add_links("https://youtu.be/BBBBBBBBBBB")

    archive.tick(tg, at(19))
    rendered, media = tg.posts[0]
    assert ["AAAAAAAAAAA" in media[0].url, "BBBBBBBBBBB" in media[1].url, len(media)] == [True, True, 2]
    assert "Архівні відео на акаунті" in rendered.caption
    assert "1. Video AAAAAAAAAAA\n2. Video BBBBBBBBBBB" in rendered.caption
    assert 'watch?v=AAAAAAAAAAA">відео 1</a> · <a href="https://www.youtube.com/watch?v=BBBBBBBBBBB">відео 2</a>' in rendered.caption
