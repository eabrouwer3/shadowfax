"""Livestock research flow with a fake zoning lookup and fake model calls."""
from app.tools import livestock


async def _setup(monkeypatch, calls):
    async def fake_zoning(location, **kw):
        return {
            "location": "x", "lat": 40.55, "lon": -111.43, "county": "Wasatch County, UT",
            "zoning": "A-20", "description": "Agricultural 20 Acre",
            "jurisdiction": "Wasatch County, UT (unincorporated)", "ordinance_url": "http://code/a20",
        }

    async def fake_kb(*a, **k):
        return []

    async def fake_research(system, prompt):
        calls.append(prompt)
        return "Pigs are permitted in A-20 on lots of 1 acre or more (16.06.020).", ["http://code/a20"]

    async def fake_haiku(system, user, schema, **kw):
        return {"verdict": "conditional", "reasoning": "allowed on 1+ acre", "constraints": ["1 acre minimum"]}

    monkeypatch.setattr(livestock, "zoning_lookup", fake_zoning)
    monkeypatch.setattr(livestock, "search_kb", fake_kb)
    monkeypatch.setattr(livestock, "research", fake_research)
    monkeypatch.setattr(livestock, "haiku_json", fake_haiku)


async def test_research_used_and_seeded_with_ordinance_link(monkeypatch):
    calls: list[str] = []
    await _setup(monkeypatch, calls)
    r = await livestock.livestock_allowed(lat=40.55, lon=-111.43, animal="pigs")
    assert r["verdict"] == "conditional"
    assert r["constraints"] == ["1 acre minimum"]
    assert r["sources"] == ["http://code/a20"]
    assert r["method"] == "web_research"
    assert "http://code/a20" in calls[0] and "A-20" in calls[0]


async def test_research_is_cached(app_client, monkeypatch):
    calls: list[str] = []
    await _setup(monkeypatch, calls)
    first = await livestock.livestock_allowed(lat=40.55, lon=-111.43, animal="pigs")
    second = await livestock.livestock_allowed(lat=40.55, lon=-111.43, animal="Pigs")
    assert len(calls) == 1
    assert first["method"] == "web_research" and second["method"] == "cached_research"
    assert second["verdict"] == "conditional"
