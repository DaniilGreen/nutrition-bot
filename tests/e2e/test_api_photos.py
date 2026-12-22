"""Снимки у приёмов через API (D-109, AC-330, AC-331)."""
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


async def test_бланк_не_хранится(client, fake_container):  # noqa: F811
    """AC-330: бланк InBody — не приём, его цифры уже в body_scans."""
    fake_container.vision = StubVision(None, scan=BLANK)
    async with client as c:
        r = await c.post("/api/meals/photo", content=JPEG, headers=_hdr())
    assert r.status_code == 200 and fake_container.media.files == {}
