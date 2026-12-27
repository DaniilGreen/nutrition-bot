"""Снимки у приёмов (D-109, AC-332) и бланки у замеров (D-110, AC-334, AC-335): сохранить,
привязать, отдать владельцу, вычистить сирот."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.application.entities import Meal, User
from app.application.photos import PhotoService
from app.domain.body_scan import BodyScan
from app.domain.value_objects import Macros
from app.infrastructure.media import DiskMedia
from tests.fakes import InMemoryBodyScanRepo, InMemoryMealRepo, InMemoryPhotoRepo, MemoryMedia

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
ME = User(telegram_id=1, name="я", locale="ru", timezone="UTC", id=1)
YOU = User(telegram_id=2, name="ты", locale="ru", timezone="UTC", id=2)


def _svc(now=NOW):
    meals = InMemoryMealRepo()
    repo, media = InMemoryPhotoRepo(meals), MemoryMedia()
    return PhotoService(repo, media, lambda: now), repo, media, meals


async def _meal(meals, user=ME) -> Meal:
    m = Macros(100, 10, 3, 10)
    return await meals.add(Meal(user_id=user.id, eaten_at=NOW, input_type="photo",
                                raw_input="фото", items=[], source_confidence=1.0, totals=m))


async def test_сохранить_привязать_отдать():
    svc, repo, media, meals = _svc()
    pid = await svc.keep(ME, b"jpeg-full", "plate", thumb=b"jpeg-small", tg_file_id="F")
    assert pid is not None
    row = repo.rows[pid]
    assert row.path.startswith("1/2026-12/") and row.thumb_path.endswith(".t.jpg")
    assert media.files[row.path] == b"jpeg-full" and row.tg_file_id == "F"
    meal = await _meal(meals)
    assert await svc.link(YOU, pid, meal.id) is False          # чужой снимок не привязать
    assert await svc.link(ME, pid, meal.id) is True
    assert await svc.link(ME, pid, meal.id + 1) is False       # уже привязан — не перевесить
    assert await svc.by_meals(ME, [meal.id]) == {meal.id: [pid]}
    assert await svc.by_meals(YOU, [meal.id]) == {}
    assert await svc.file(ME, pid, "thumb") == b"jpeg-small"
    assert await svc.file(ME, pid) == b"jpeg-full"
    assert await svc.file(YOU, pid) is None


async def test_ненужный_вид_и_пустой_снимок_не_хранятся():
    svc, repo, media, _ = _svc()
    assert await svc.keep(ME, b"", "plate") is None
    assert await svc.keep(ME, b"x", "receipt") is None
    assert repo.rows == {} and media.files == {}


async def test_сбой_диска_не_ломает_запись():
    class Broken(MemoryMedia):
        def write(self, path, data):
            raise OSError("диск полон")

    svc = PhotoService(InMemoryPhotoRepo(), Broken(), lambda: NOW)
    assert await svc.keep(ME, b"jpeg", "plate") is None


async def test_сироты_старше_двух_суток_уходят_с_файлами():
    """AC-332: приём удалён, карточка брошена — при следующем снимке их нет; свежая сирота и
    файл, нужный другой строке, живы."""
    svc, repo, media, meals = _svc()
    old = NOW - timedelta(days=3)
    meal = await _meal(meals)
    linked = await svc.keep(ME, b"A", "plate")
    await svc.link(ME, linked, meal.id)
    dropped = await svc.keep(ME, b"B", "plate")                # брошенная карточка
    twin_old = await svc.keep(ME, b"C", "plate")               # тот же снимок дважды
    twin_new = await svc.keep(ME, b"C", "plate")
    await svc.link(ME, twin_new, meal.id)
    for pid in (linked, dropped, twin_old):
        repo.rows[pid] = replace(repo.rows[pid], created_at=old)
    meals._meals.clear()                                       # приём удалён → SET NULL
    fresh = await svc.keep(ME, b"D", "plate")                  # сирота, но свежая
    assert set(repo.rows) == {twin_new, fresh}
    paths = {repo.rows[twin_new].path, repo.rows[fresh].path}
    assert set(media.files) == paths                           # файл «C» нужен twin_new


async def test_бланк_к_замеру_последний_снимок_и_сирота_после_удаления():
    """AC-334, AC-335: бланк привязан к замеру, а не к приёму; повтор того же бланка — последний
    снимок у замера; удалённый замер и брошенная карточка бланка — сироты."""
    meals, scans = InMemoryMealRepo(), InMemoryBodyScanRepo()
    repo, media = InMemoryPhotoRepo(meals, scans), MemoryMedia()
    clock = [NOW]
    svc = PhotoService(repo, media, lambda: clock[0])
    scan, _ = await scans.upsert(BodyScan(measured_at=NOW, weight_kg=91.8, body_fat_kg=19.8,
                                          fat_free_kg=72.0, user_id=ME.id), None)
    first = await svc.keep(ME, b"blank-1", "scan")
    meal = await _meal(meals)
    assert await svc.link(ME, first, meal.id) is False         # бланк — не к приёму
    assert await svc.link_scan(YOU, first, scan.id) is False   # чужой — нет
    assert await svc.link_scan(ME, first, scan.id) is True
    assert await svc.link_scan(ME, first, scan.id + 1) is False   # уже привязан
    plate = await svc.keep(ME, b"plate", "plate")
    assert await svc.link_scan(ME, plate, scan.id) is False    # блюдо — не к замеру
    second = await svc.keep(ME, b"blank-2", "scan")
    await svc.link_scan(ME, second, scan.id)
    assert await svc.by_scans(ME, [scan.id]) == {scan.id: second}
    assert await svc.by_scans(YOU, [scan.id]) == {}
    dropped = await svc.keep(ME, b"blank-3", "scan")           # карточка брошена
    await scans.delete(ME.id, scan.id)                         # замер удалён → SET NULL
    for photo in repo.rows.values():                           # часы теста, а не настоящие
        photo.created_at = NOW
    clock[0] = NOW + timedelta(days=3)
    await svc.keep(ME, b"fresh", "plate")
    assert first not in repo.rows and second not in repo.rows and dropped not in repo.rows
    assert b"blank-1" not in media.files.values() and b"blank-2" not in media.files.values()


def test_диск_не_выпускает_за_корень(tmp_path):
    disk = DiskMedia(str(tmp_path / "media"))
    disk.write("1/2026-12/a.jpg", b"x")
    assert disk.read("1/2026-12/a.jpg") == b"x" and disk.read("1/nope.jpg") is None
    assert not list((tmp_path / "media").rglob("*.part"))     # запись целиком, без хвостов
    for bad in ("../etc/passwd", "/etc/passwd", "1/../../x"):
        with pytest.raises(ValueError):
            disk.read(bad)
    disk.remove("1/2026-12/a.jpg")
    disk.remove("1/2026-12/a.jpg")                             # повтор безвреден
    assert disk.read("1/2026-12/a.jpg") is None
