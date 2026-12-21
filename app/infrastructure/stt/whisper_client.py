"""SttPort через API OpenAI: сперва сервис малинки (GigaAM), облачный Whisper запасным (D-105)."""
from __future__ import annotations

import logging

from openai import AsyncOpenAI

from app.application.ports import SttPort

log = logging.getLogger(__name__)


class OpenAiStt:
    def __init__(
        self, client: AsyncOpenAI, model: str, meter: object | None = None
    ) -> None:
        self._client = client
        self._model = model
        # AI-PRINCIPLES §2: голос тарифицируется за МИНУТЫ. До 08.09.2026 он не
        # учитывался вовсе, и месячный лимит его не видел.
        self._meter = meter

    async def transcribe(self, audio: bytes, *, filename: str = "voice.ogg") -> str:
        result = await self._client.audio.transcriptions.create(
            model=self._model,
            file=(filename, audio),
            language="ru",
            # Длительность нужна для учёта: обычный json её не отдаёт, а считать
            # минуты по размеру файла нельзя — битрейт у каждого клиента свой.
            response_format="verbose_json",
        )
        await self._note(getattr(result, "duration", None))
        return (result.text or "").strip()

    async def _note(self, seconds: float | None) -> None:
        if self._meter is None or not seconds:
            return
        try:
            await self._meter.note_audio(model=self._model, seconds=float(seconds))
        except Exception:  # noqa: BLE001 — учёт не должен ронять расшифровку
            log.warning("не удалось записать расход на голос", exc_info=True)


class FallbackStt:
    """D-105: локальный сервис первым, облако — если он лежит, занят или не ответил вовремя.

    Локальный бесплатный и в счётчик не пишется; облако считает свой meter, как раньше.
    Нет облака (нет ключа OpenAI) — ошибка локального уходит вызывающему.
    """

    def __init__(self, primary: SttPort, backup: SttPort | None = None) -> None:
        self._primary = primary
        self._backup = backup

    async def transcribe(self, audio: bytes, *, filename: str = "voice.ogg") -> str:
        try:
            return await self._primary.transcribe(audio, filename=filename)
        except Exception as exc:  # noqa: BLE001 — любой сбой локального уводит в облако
            if self._backup is None:
                raise
            log.warning("локальное распознавание не ответило, ухожу в облако: %s", exc)
            return await self._backup.transcribe(audio, filename=filename)
