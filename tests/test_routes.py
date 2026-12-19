import pytest
from aiohttp import web

from booru_bridge.routes import BridgeState, register

API = {"1": {"class_type": "EmptyImage", "inputs": {}}}


@pytest.fixture
async def client(aiohttp_client, tmp_path):
    routes = web.RouteTableDef()
    register(routes, BridgeState(["https://ok.example"], "ok", str(tmp_path)))
    app = web.Application()
    app.add_routes(routes)
    return await aiohttp_client(app)


async def test_info(client):
    d = await (await client.get("/booru_bridge/info")).json()
    assert d["middleware"] == "ok" and d["origins"] == ["https://ok.example"] and d["version"]


async def test_roundtrip_and_validation(client):
    r = await client.post("/booru_bridge/workflows", json={"name": " Hi ", "ui": None, "api": API})
    assert r.status == 200
    saved = await r.json()
    got = await (await client.get("/booru_bridge/workflows/" + saved["id"])).json()
    assert got["name"] == "Hi" and got["api"] == API and got["ui"] is None
    assert (await (await client.get("/booru_bridge/workflows")).json())["workflows"][0]["id"] == saved["id"]
    assert (await client.get("/booru_bridge/workflows/nope")).status == 404
    assert (await client.get("/booru_bridge/workflows/..%2f..%2fx")).status == 404
    for bad in ({}, {"name": "", "api": API}, {"name": "x" * 121, "api": API}, {"name": "a", "api": {}},
                {"name": "a", "api": {"1": {"inputs": {}}}}, {"name": "a", "api": API, "ui": []},
                {"name": "a", "api": {"1": 5}}):
        r = await client.post("/booru_bridge/workflows", json=bad)
        assert r.status == 400 and "error" in await r.json(), bad
    r = await client.post("/booru_bridge/workflows", data="not json")
    assert r.status == 400


async def test_oversize_rejected(client):
    r = await client.post("/booru_bridge/workflows", data=b"x" * (20 * 1024 * 1024 + 1))
    assert r.status == 413


async def test_write_protection(client):
    body = {"name": "a", "api": API}
    host = f"{client.host}:{client.port}"
    assert (await client.post("/booru_bridge/workflows", json=body, headers={"Origin": "https://ok.example"})).status == 403
    assert (await client.post("/booru_bridge/workflows", json=body, headers={"Origin": "https://evil.example"})).status == 403
    assert (await client.post("/booru_bridge/workflows", json=body, headers={"Origin": "http://" + host})).status == 200


@pytest.fixture
async def notified(aiohttp_client, tmp_path):
    events = []
    routes = web.RouteTableDef()
    register(routes, BridgeState(["https://ok.example"], "ok", str(tmp_path), notify=lambda e, d: events.append((e, d))))
    app = web.Application()
    app.add_routes(routes)
    return await aiohttp_client(app), events


async def test_info_lists_sync(client):
    d = await (await client.get("/booru_bridge/info")).json()
    assert "sync" in d["features"]


async def test_update_event_only_on_change(notified):
    client, events = notified
    body = {"name": "Flow", "ui": None, "api": API, "path": "workflows/Flow.json"}
    first = await (await client.post("/booru_bridge/workflows", json=body)).json()
    assert first["changed"] is True and len(first["hash"]) == 16
    assert events == [("booru_bridge.workflow_updated",
                       {"id": first["id"], "name": "Flow", "updated": first["updated"], "hash": first["hash"]})]
    same = await (await client.post("/booru_bridge/workflows", json={**body, "id": first["id"]})).json()
    assert same["changed"] is False and len(events) == 1
    api2 = {"1": {"class_type": "EmptyImage", "inputs": {"width": 64}}}
    moved = await (await client.post("/booru_bridge/workflows", json={**body, "id": first["id"], "api": api2})).json()
    assert moved["id"] == first["id"] and moved["changed"] is True and moved["hash"] != first["hash"]
    assert len(events) == 2 and events[1][1]["hash"] == moved["hash"]
    got = await (await client.get("/booru_bridge/workflows/" + first["id"])).json()
    assert got["hash"] == moved["hash"] and got["api"] == api2


async def test_rename_keeps_id_and_graph(notified):
    client, events = notified
    first = await (await client.post("/booru_bridge/workflows", json={"name": "Old", "api": API, "path": "workflows/Old.json"})).json()
    r = await client.post("/booru_bridge/workflows", json={"id": first["id"], "name": "New", "path": "workflows/New.json"})
    assert r.status == 200
    renamed = await r.json()
    assert renamed["id"] == first["id"] and renamed["name"] == "New"
    got = await (await client.get("/booru_bridge/workflows/" + first["id"])).json()
    assert got["api"] == API and got["name"] == "New"
    assert (await client.post("/booru_bridge/workflows", json={"id": "missing-1", "name": "x"})).status == 404
    for bad in ({"name": "a", "api": API, "id": "../x"}, {"name": "a", "api": API, "path": ""},
                {"name": "a", "api": API, "path": "a\nb"}, {"name": "a", "api": API, "path": "x" * 513},
                {"name": "a", "path": "p"}):
        assert (await client.post("/booru_bridge/workflows", json=bad)).status == 400, bad


async def test_paths_only_for_same_origin(notified):
    client, _ = notified
    await client.post("/booru_bridge/workflows", json={"name": "Flow", "api": API, "path": "workflows/Flow.json"})
    own = (await (await client.get("/booru_bridge/workflows")).json())["workflows"][0]
    assert own["path"] == "workflows/Flow.json" and own["hash"]
    other = (await (await client.get("/booru_bridge/workflows", headers={"Origin": "https://ok.example"})).json())["workflows"][0]
    assert "path" not in other and other["hash"] == own["hash"]


async def test_broken_notifier_does_not_fail_the_save(aiohttp_client, tmp_path):
    def boom(event, data):
        raise RuntimeError("socket gone")
    routes = web.RouteTableDef()
    register(routes, BridgeState([], "ok", str(tmp_path), notify=boom))
    app = web.Application()
    app.add_routes(routes)
    client = await aiohttp_client(app)
    assert (await client.post("/booru_bridge/workflows", json={"name": "a", "api": API})).status == 200
