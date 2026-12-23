"""Репорт о баге по первому слову сообщения (FR-26.1).

Без модели: слово стоит в начале и не продолжается буквой, поэтому «багет с сыром» — еда,
а «баг, молоко 2 г вместо 100» — репорт.
"""
from __future__ import annotations

import re

_BUG = re.compile(r"\W*(?:это\s+)?баг(?:[\s-]?репорт)?(?!\w)\W*", re.IGNORECASE)


def bug_text(text: str | None) -> str | None:
    """Что сказано после «баг»: «» — одно слово без описания, None — не репорт."""
    m = _BUG.match(text or "")
    return None if m is None else (text or "")[m.end():].strip()


def demo() -> None:
    for said, rest in (
        ("баг: молоко 100 г записал как 2 г", "молоко 100 г записал как 2 г"),
        ("Это баг, конфета одна", "конфета одна"),
        ("Багрепорт   ✅ Записал · 12:21", "Записал · 12:21"),
        ("🐛 баг-репорт — не тот день", "не тот день"),
        ("Баг.", ""),
    ):
        assert bug_text(said) == rest, (said, bug_text(said))
    for food in ("багет с сыром", "Это багет", "у меня баг", "багажник", "баги", "кофе", "", None):
        assert bug_text(food) is None, food
    print("bug_words: ок")


if __name__ == "__main__":
    demo()
