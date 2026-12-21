"""D-105: голос сперва в общий сервис малинки, облако — только если он не ответил."""
import pytest

from app.config import Settings
from app.container import build_stt
from app.infrastructure.stt.whisper_client import FallbackStt, OpenAiStt
from tests.fakes import StubStt

URL = "http://stt:8770/v1"


class Broken:
    async def transcribe(self, audio: bytes, *, filename: str = "voice.ogg") -> str:
        raise ConnectionError("stt down")


async def test_локальный_ответил_облако_не_трогаем():
    cloud = StubStt("облако")
    stt = FallbackStt(StubStt("200 г куриной грудки"), cloud)
    assert await stt.transcribe(b"x", filename="voice.mp4") == "200 г куриной грудки"
    assert cloud.seen_filename is None


async def test_локальный_лежит_уходим_в_облако_с_тем_же_именем_файла():
    cloud = StubStt("овсянка 60 г")
    text = await FallbackStt(Broken(), cloud).transcribe(b"x", filename="voice.mp4")
    assert text == "овсянка 60 г"
    assert cloud.seen_filename == "voice.mp4"  # Safari пишет mp4: имя решает, какой парсер


async def test_без_облака_ошибка_доходит_до_вызывающего():
    with pytest.raises(ConnectionError):
        await FallbackStt(Broken(), None).transcribe(b"x")


def _s(**kw) -> Settings:
    kw.setdefault("openai_api_key", "")
    return Settings(_env_file=None, **kw)


def test_сборка_по_настройкам():
    both = build_stt(_s(openai_api_key="sk-test", stt_base_url=URL))
    assert isinstance(both, FallbackStt) and isinstance(both._backup, OpenAiStt)
    assert both._primary._client.max_retries == 0  # лежит — сразу в облако
    assert isinstance(build_stt(_s(openai_api_key="sk-test")), OpenAiStt)
    only_local = build_stt(_s(stt_base_url=URL))
    assert isinstance(only_local, FallbackStt) and only_local._backup is None
    assert build_stt(_s()) is None
