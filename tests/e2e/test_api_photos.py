"""Снимки у приёмов и бланки у замеров через API (D-109, D-110, AC-330, AC-331, AC-334)."""
from __future__ import annotations

import json
from uuid import uuid4

from tests.e2e.test_api_photo import JPEG, EchoNlu, _all, _plate, client  # noqa: F401
from tests.e2e.test_api_week_scans import BLANK
from tests.fakes import StubVision
from tests.initdata_fixtures import USER, valid


def _hdr(**over):
    return {"X-Telegram-Init-Data": valid(**over), "Idempotency-Key": uuid4().hex}


async def _plate_meal(c, fc) -> dict:
    fc.vision = StubVision(None, _plate())
    fc.nlu = EchoNlu()
    d = (await c.post("/api/meals/photo", content=JPEG, headers=_hdr())).json()
    assert "photo_id" not in d   # снимок едет в черновике на сервере, клиенту знать не нужно
    r = await c.post("/api/meals/photo/commit", headers=_hdr(), json={
        "draft_id": d["draft_id"], "components": _all(d),
    })
    assert r.status_code == 200, r.text
    return r.json()["meal"]


async def test_снимок_блюда_привязан_к_приёму_и_виден_в_дне(client, fake_container):  # noqa: F811
    """AC-330: фото → «Записать» → у приёма снимок; файл лежит по пути ‹user›/‹месяц›/‹sha›."""
    async with client as c:
        meal = await _plate_meal(c, fake_container)
        day = (await c.get("/api/day", headers=_hdr())).json()
        shot = next(m for m in day["meals"] if m["id"] == meal["id"])["photos"]
        assert len(shot) == 1
        r = await c.get(f"/api/photos/{shot[0]}", headers=_hdr())
        assert r.status_code == 200 and r.content == JPEG
        assert r.headers["content-type"] == "image/jpeg"
        assert "immutable" in r.headers["cache-control"] and "private" in r.headers["cache-control"]
        # Превью у снимка из мини-аппа нет — отдаётся целый (D-109).
        thumb = await c.get(f"/api/photos/{shot[0]}?size=thumb", headers=_hdr())
        assert thumb.status_code == 200 and thumb.content == JPEG
        assert (await c.get(f"/api/photos/{shot[0]}?size=huge", headers=_hdr())).status_code == 400
    (path,) = fake_container.media.files
    assert path.endswith(".jpg") and path.count("/") == 2


async def test_чужой_и_несуществующий_снимок_одно_404(client, fake_container):  # noqa: F811
    """AC-331: снимок только владельцу; чужой не отличить от несуществующего."""
    async with client as c:
        meal = await _plate_meal(c, fake_container)
        day = (await c.get("/api/day", headers=_hdr())).json()
        pid = next(m for m in day["meals"] if m["id"] == meal["id"])["photos"][0]
        other = json.dumps({**USER, "id": 778}, ensure_ascii=False, separators=(",", ":"))
        stranger = await c.get(f"/api/photos/{pid}", headers=_hdr(user=other))
        missing = await c.get(f"/api/photos/{pid + 100}", headers=_hdr())
        anon = await c.get(f"/api/photos/{pid}")
    assert stranger.status_code == 404 and missing.status_code == 404
    assert stranger.json() == missing.json()
    assert anon.status_code == 401


async def test_бланк_хранится_у_замера(client, fake_container):  # noqa: F811
    """AC-334: бланк → «Сохранить» → у замера `photo`; тот же бланк ещё раз — последний снимок."""
    fake_container.vision = StubVision(None, scan=BLANK)
    async with client as c:
        await c.get("/api/me", headers=_hdr())
        shots = []
        for _ in range(2):
            d = (await c.post("/api/meals/photo", content=JPEG, headers=_hdr())).json()
            assert d["kind"] == "body_scan" and d["scan"]["photo"] is None   # ещё не замер
            r = await c.post("/api/body-scans", headers=_hdr(),
                             json={"draft_id": d["draft_id"], "fields": {}, "confirmed": True})
            assert r.status_code == 200, r.text
            shots.append(r.json()["scan"]["photo"])
        ov = (await c.get("/api/body-scans", headers=_hdr())).json()
        blank = await c.get(f"/api/photos/{shots[1]}", headers=_hdr())
    assert shots[0] and shots[1] and shots[0] != shots[1]
    assert [s["photo"] for s in ov["scans"]] == [shots[1]]     # один замер, последний снимок
    assert blank.status_code == 200 and blank.content == JPEG


async def test_бланк_без_чисел_не_хранится(client, fake_container):  # noqa: F811
    """D-110: отказ чтения — снимку не к чему привязаться."""
    from dataclasses import replace

    fake_container.vision = StubVision(None, scan=replace(BLANK, weight_kg=None,
                                                          body_fat_kg=None))
    async with client as c:
        d = (await c.post("/api/meals/photo", content=JPEG, headers=_hdr())).json()
    assert d["kind"] == "unknown" and fake_container.media.files == {}
