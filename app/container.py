"""Composition root: собирает зависимости и выдаёт Assistant на сессию.

Единственное место, где «склеены» конкретные реализации портов. Сервисы и домен
про это не знают.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.application.assistant import Assistant
from app.application.body_scans import BodyScanService
from app.application.coach import Coach, CoachPort
from app.application.meal_service import MealService
from app.application.period import PeriodService
from app.application.photos import PhotoService
from app.application.ports import NluPort, SttPort, VisionPort
from app.application.stats_service import StatsService
from app.application.week_note import WeekNoteService
from app.application.weight_service import WeightService
from app.clock import Clock, utcnow
from app.config import Settings
from app.infrastructure.db.base import Database
from app.infrastructure.db.repositories import (
    SqlBodyScanRepo,
    SqlBugRepo,
    SqlMealRepo,
    SqlPhotoRepo,
    SqlProductRepo,
    SqlSpendRepo,
    SqlUserRepo,
    SqlWeightRepo,
)
from app.infrastructure.media import DiskMedia


def _anthropic(settings: Settings, *, max_retries: int) -> object | None:
    """Клиент Anthropic или None, если ключа нет. Таймаут явный — у SDK по умолчанию десять
    минут (AI-PRINCIPLES §1); повторы — только там, где нет своего цикла."""
    key = settings.anthropic_api_key.get_secret_value()
    if not key:
        return None
    from anthropic import AsyncAnthropic

    return AsyncAnthropic(api_key=key, max_retries=max_retries, timeout=settings.openai_timeout_s)


async def check_provider(settings: Settings) -> None:
    """AC-264: при Claude — до polling убедиться, что ключ принят и каждая модель маршрута
    доступна аккаунту (`models.retrieve` бесплатен). Исключение — пусть процесс упадёт: деплой
    покраснеет сразу, а не бот будет отвечать «недоступна» на каждое сообщение."""
    if settings.llm_provider != "anthropic":
        return
    client = _anthropic(settings, max_retries=settings.openai_max_retries)
    if client is None:
        raise RuntimeError("ANTHROPIC_API_KEY не задан (LLM_PROVIDER=anthropic)")
    try:
        for model in sorted({settings.model_for(r) for r in ("nlu", "vision", "coach")}):
            await client.models.retrieve(model)
    finally:
        await client.close()


def build_nlu(settings: Settings, meter: object | None = None) -> NluPort:
    if settings.use_fake_nlu:
        from app.infrastructure.nlu.fake_nlu import FakeNlu

        return FakeNlu()

    if settings.llm_provider == "anthropic":
        # max_retries=0: у разбора свой цикл повторов (AI-PRINCIPLES §1), общий с OpenAI.
        client = _anthropic(settings, max_retries=0)
        if client is None:
            raise RuntimeError("ANTHROPIC_API_KEY не задан (LLM_PROVIDER=anthropic)")
        from app.infrastructure.nlu.claude_nlu import ClaudeNlu

        return ClaudeNlu(
            client, settings.model_for("nlu"), sample_k=settings.sample_k, meter=meter,
            effort=settings.nlu_effort, thinking_off=settings.thinking_off_for("nlu"),
            fast=settings.claude_fast,
        )

    if settings.llm_provider == "openai":
        if not settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY не задан (или включите USE_FAKE_NLU=true)")
        from openai import AsyncOpenAI

        from app.infrastructure.nlu.openai_nlu import OpenAiNlu

        return OpenAiNlu(
            # max_retries=0: у разбора свой цикл повторов, вложенные повторы SDK превращали
            # одну попытку в 3 × 5 запросов (AI-PRINCIPLES §1).
            AsyncOpenAI(api_key=settings.openai_api_key, max_retries=0),
            settings.model_for("nlu"),
            sample_k=settings.sample_k,
            # AI-PRINCIPLES §2: разбор — основная статья трат, и до 08.09.2026
            # она не считалась вовсе.
            meter=meter,
        )

    raise RuntimeError(f"Неизвестный LLM_PROVIDER: {settings.llm_provider}")


def build_stt(settings: Settings, meter: object | None = None) -> SttPort | None:
    """D-105: сервис малинки первым, облачный Whisper запасным; нет ни того, ни другого — None.
    От LLM_PROVIDER не зависит: у Claude распознавания речи нет (NFR-6)."""
    from openai import AsyncOpenAI

    from app.infrastructure.stt.whisper_client import FallbackStt, OpenAiStt

    cloud = None
    if settings.openai_api_key:
        cloud = OpenAiStt(
            AsyncOpenAI(
                api_key=settings.openai_api_key, max_retries=settings.openai_max_retries,
                timeout=settings.openai_timeout_s,
            ),
            settings.openai_stt_model,
            meter,
        )
    if not settings.stt_base_url:
        return cloud
    # Без SDK-повторов: лежит или занят — сразу в облако, а не ждать. Счётчика нет: бесплатно.
    local = OpenAiStt(
        AsyncOpenAI(
            api_key="local", base_url=settings.stt_base_url, max_retries=0,
            timeout=settings.stt_local_timeout_s,
        ),
        "gigaam",
    )
    return FallbackStt(local, cloud)


def build_vision(settings: Settings, meter: object | None = None) -> VisionPort | None:
    """Vision (фото, этикетки, бланки) доступен только при ключе своего провайдера; иначе None."""
    if settings.llm_provider == "anthropic":
        client = _anthropic(settings, max_retries=settings.openai_max_retries)
        if client is None:
            return None
        from app.infrastructure.vision.claude_vision import ClaudeVision

        return ClaudeVision(
            client, settings.model_for("vision"), meter,
            effort=settings.vision_effort, thinking_off=settings.claude_thinking_off,
            fast=settings.claude_fast,
        )
    if not settings.openai_api_key:
        return None
    from openai import AsyncOpenAI

    from app.infrastructure.vision.openai_vision import OpenAiVision

    return OpenAiVision(
        AsyncOpenAI(
            api_key=settings.openai_api_key, max_retries=settings.openai_max_retries,
            timeout=settings.openai_timeout_s,
        ),
        settings.model_for("vision"),
        meter,
    )


def build_coach_port(settings: Settings, meter: object | None = None) -> CoachPort | None:
    """Ассистент вкладки AI доступен только при наличии ключа; иначе None —
    молча притворяться работающим хуже, чем честно сказать «недоступен»."""
    if settings.llm_provider == "anthropic":
        client = _anthropic(settings, max_retries=settings.openai_max_retries)
        if client is None:
            return None
        from app.infrastructure.nlu.claude_coach import ClaudeCoach

        return ClaudeCoach(
            client, settings.model_for("coach"), meter, effort=settings.coach_effort,
            fast=settings.claude_fast,
        )
    if not settings.openai_api_key:
        return None
    from openai import AsyncOpenAI

    from app.infrastructure.nlu.openai_coach import OpenAiCoach

    return OpenAiCoach(
        AsyncOpenAI(
            api_key=settings.openai_api_key, max_retries=settings.openai_max_retries,
            timeout=settings.openai_timeout_s,
        ),
        settings.model_for("coach"),
        meter,
    )


@dataclass
class Container:
    settings: Settings
    db: Database
    nlu: NluPort
    stt: SttPort | None = None
    vision: VisionPort | None = None
    coach_port: CoachPort | None = None
    clock: Clock = utcnow

    @classmethod
    def create(cls, settings: Settings) -> Container:
        # NFR-6: модель чужого провайдера в любом маршруте — отказ на старте (деплой покраснеет),
        # а не 404 на первом сообщении. Проверяем все три, даже если ключа маршрута нет.
        for route in ("nlu", "vision", "coach"):
            settings.model_for(route)  # type: ignore[arg-type]
        # БД собираем первой: счётчику трат нужна фабрика сессий, а он нужен
        # разбору и голосу (AI-PRINCIPLES §2).
        db = Database(settings.database_url, echo=settings.db_echo)
        from app.infrastructure.spend_meter import SpendMeter

        return cls(
            settings=settings,
            db=db,
            nlu=build_nlu(settings, SpendMeter(db.session_factory, "nlu")),
            stt=build_stt(settings, SpendMeter(db.session_factory, "stt")),
            vision=build_vision(settings, SpendMeter(db.session_factory, "vision")),
            coach_port=build_coach_port(settings, SpendMeter(db.session_factory, "coach")),
        )

    def spend_for(self, session: AsyncSession) -> SqlSpendRepo:
        """Учёт трат отдельным входом: экрану настроек нужен только счётчик,
        собирать ради него весь Assistant незачем."""
        return SqlSpendRepo(session)

    def coach_for(self, session: AsyncSession) -> Coach | None:
        """Ассистент вкладки AI. None — если ключа нет."""
        if self.coach_port is None:
            return None
        users = SqlUserRepo(session)
        meals = SqlMealRepo(session)
        stats = StatsService(meals, users, self.settings.default_goal(), self.clock)
        return Coach(
            self.coach_port,
            SqlSpendRepo(session),
            stats,
            self.settings.ai_month_limit_usd,
            meals,
            SqlWeightRepo(session),
            SqlProductRepo(session),
            SqlBodyScanRepo(session),
        )

    def body_scans_for(self, session: AsyncSession) -> BodyScanService:
        """Замеры состава (§6.24) и недельный баланс с полом по обмену (§6.23)."""
        users = SqlUserRepo(session)
        stats = StatsService(SqlMealRepo(session), users, self.settings.default_goal(), self.clock)
        return BodyScanService(
            SqlBodyScanRepo(session), users, SqlWeightRepo(session), stats, self.clock
        )

    def photos_for(self, session: AsyncSession) -> PhotoService:
        """Снимки у приёмов (D-109)."""
        return PhotoService(SqlPhotoRepo(session), DiskMedia(self.settings.media_dir), self.clock)

    def period_for(self, session: AsyncSession) -> PeriodService:
        """Новые «Итоги» (D-108): итог периода и «Проверь записи»."""
        assistant, users = self.assistant_for(session)
        return PeriodService(assistant, users, SqlProductRepo(session), self.clock)

    def week_note_for(self, session: AsyncSession) -> WeekNoteService:
        """Вывод недели (FR-53)."""
        assistant, users = self.assistant_for(session)
        return WeekNoteService(assistant, users, self.body_scans_for(session), self.clock)

    def assistant_for(self, session: AsyncSession) -> tuple[Assistant, SqlUserRepo]:
        users = SqlUserRepo(session)
        products = SqlProductRepo(session)
        meals = SqlMealRepo(session)
        weights = SqlWeightRepo(session)

        bugs = SqlBugRepo(session)

        meal_service = MealService(products, meals, self.clock)
        weight_service = WeightService(weights, self.clock)
        stats_service = StatsService(meals, users, self.settings.default_goal(), self.clock)
        # D-106: зонам дня нужно поддержание из замеров — тот же сервис, что у «Итогов».
        scans = BodyScanService(SqlBodyScanRepo(session), users, weights, stats_service, self.clock)
        assistant = Assistant(
            self.nlu, products, meal_service, weight_service, stats_service,
            self.stt, bugs, self.vision,
            SqlSpendRepo(session), self.settings.ai_month_limit_usd, scans=scans,
        )
        return assistant, users
