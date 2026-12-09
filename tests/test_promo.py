import json

from bot import promo
from tests.test_compose import ADMIN, bot, msg  # noqa: F401  (bot is a fixture)

TEXT = "/promo\n\U0001F5A4 Madmans Esprit\nНовини українською\nПерейти - t.me/madmans_esprit_news\nA - https://a.com | B - https://b.com"


def test_parse_keeps_formatting_and_reads_buttons():
    # "🖤" is two UTF-16 units; the bold "Madmans" sits after it.
    bold = {"type": "bold", "offset": 10, "length": 7}
    body, entities, keyboard = promo.parse(TEXT, [{"type": "bot_command", "offset": 0, "length": 6}, bold])
    assert body == "\U0001F5A4 Madmans Esprit\nНовини українською"
    assert entities == [{"type": "bold", "offset": 3, "length": 7}]
    assert body.encode("utf-16-le")[6:20].decode("utf-16-le") == "Madmans"
    assert keyboard == {"inline_keyboard": [
        [{"text": "Перейти", "url": "https://t.me/madmans_esprit_news"}],
        [{"text": "A", "url": "https://a.com"}, {"text": "B", "url": "https://b.com"}],
    ]}


def test_parse_needs_text_and_buttons():
    assert promo.parse("/promo just text") is None
    assert promo.parse("/promo\nGo - https://a.com") is None


def test_promo_preview_and_publish(bot):
    bot.handle(msg(text=TEXT))
    preview, question = bot.telegram.named("sendMessage")
    assert preview["chat_id"] == str(ADMIN) and "madmans_esprit_news" in preview["reply_markup"]
    assert question["reply_to_message_id"] == 101
    click = {"from": {"id": ADMIN}, "id": "q", "data": "promo:pub", "message": {
        "message_id": 102,
        "reply_to_message": {"message_id": 101, "reply_markup": json.loads(preview["reply_markup"])}}}
    bot.handle({"callback_query": click})
    bot.handle({"callback_query": click})  # double click
    copies = bot.telegram.named("copyMessage")
    assert len(copies) == 1 and copies[0]["chat_id"] == "@c" and copies[0]["message_id"] == 101
    assert "madmans_esprit_news" in copies[0]["reply_markup"]
    assert bot.telegram.named("editMessageText")[-1]["text"] == "✅ Опубліковано"


def test_promo_with_photo_and_help(bot):
    bot.handle(msg(caption=TEXT, photo=[{"file_id": "small"}, {"file_id": "big"}]))
    photo = bot.telegram.named("sendPhoto")[0]
    assert photo["photo"] == "big" and photo["caption"].startswith("\U0001F5A4")
    bot.handle(msg(text="/promo"))
    assert "Як зробити рекламний пост" in bot.telegram.named("sendMessage")[-1]["text"]
