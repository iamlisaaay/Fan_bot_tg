"""Tells the admin when something stops working, so the channel doesn't go quiet unnoticed.

- a platform fails several checks in a row (and when it works again);
- DeepL fails while a key is set, e.g. the free characters are used up;
- nothing was published from any account for several days.

Everything here lives in memory: after a restart the bot simply starts watching again.
"""
from __future__ import annotations

import time

from . import translate
from .telegram import Telegram

DAY = 86400


class Health:
    def __init__(self, cfg: dict):
        settings = cfg.get("health") or {}
        self.fail_rounds = settings.get("fail_rounds", 3)
        self.silence_days = settings.get("silence_days", 7)
        self.fails: dict[str, int] = {}
        self.deepl_reported = ""
        self.silence_reported = False

    def round(self, telegram: Telegram, platform: str, ok: bool) -> None:
        """Called after every check of a platform."""
        count = 0 if ok else self.fails.get(platform, 0) + 1
        if ok and self.fails.get(platform, 0) >= self.fail_rounds:
            telegram.alert_admin(f"✅ {platform} знову працює.")
        elif count == self.fail_rounds:
            telegram.alert_admin(
                f"⚠️ {platform}: {count} перевірки поспіль з помилкою. "
                "Нові пости звідти зараз не приходять. Подробиці – в логах на Render."
            )
        self.fails[platform] = count

    def check(self, telegram: Telegram, last_post: float, now: float | None = None) -> None:
        """Called once per round, after all platforms."""
        now = now or time.time()
        problem = translate.deepl_problem
        if problem and problem != self.deepl_reported:
            telegram.alert_admin(
                f"⚠️ Перекладач DeepL не працює: {problem}\n"
                "Поки що бот перекладає запасними перекладачами, але гірше або взагалі без перекладу."
            )
        elif not problem and self.deepl_reported:
            telegram.alert_admin("✅ DeepL знову перекладає.")
        self.deepl_reported = problem

        quiet_days = (now - last_post) / DAY
        if quiet_days >= self.silence_days and not self.silence_reported:
            self.silence_reported = True
            telegram.alert_admin(
                f"Вже {int(quiet_days)} днів не було жодного нового поста з X чи YouTube. "
                "Може, гурт просто мовчить, а може, щось зламалось – варто глянути в логи на Render."
            )
        elif quiet_days < self.silence_days:
            self.silence_reported = False
