import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from adapter import map_chat, map_message  # noqa: E402


def test_map_message():
    m = map_message({"server_id": "9", "conv_id": "0:1:1:2", "text": "oi",
                     "own": False, "time": 123, "kind": "text"},
                    {"username": "maria", "name": "Maria"})
    assert m["id"] == "9" and m["from_me"] is False
    assert m["author"] == "maria" and m["at"] == 123


def test_map_chat():
    c = map_chat({"conv_id": "0:1:1:2", "name": "Maria",
                  "username": "@maria", "unread": 1})
    assert c["id"] == "0:1:1:2" and c["username"] == "maria"
    assert c["unread"] is True


def test_qr_link_from_log_last_wins():
    from adapter import qr_link_from_log
    text = ("open this link on your phone: https://vm.tiktok.com/old/\n"
            "waiting for scan...\n"
            "or open this link on your phone: https://vm.tiktok.com/new/\n")
    assert qr_link_from_log(text) == "https://vm.tiktok.com/new/"
    assert qr_link_from_log("sem qr") is None


def _adapter_with_log(tmp_path, monkeypatch, text):
    import adapter as mod
    log = tmp_path / "relttk.log"
    log.write_text(text)
    monkeypatch.setattr(mod, "QR_LOG", str(log))
    monkeypatch.setattr(mod, "QR_WAIT_SECONDS", 2)
    return mod, mod.Adapter(), log


def test_pedir_qr_reinicia_login_e_mostra_qr_novo(tmp_path, monkeypatch):
    import asyncio, json
    mod, a, log = _adapter_with_log(
        tmp_path, monkeypatch,
        "open this link on your phone: https://vm.tiktok.com/old/\n")
    calls = []

    async def fake_relttk(method, path, payload=None):
        calls.append((method, path))
        with open(log, "a") as f:
            f.write("open this link on your phone: https://vm.tiktok.com/new/\n")
        return {"ok": True, "state": "qr"}
    a.relttk = fake_relttk
    resp = asyncio.run(a.qr(None))
    body = json.loads(resp.body)
    assert resp.status == 200
    assert calls == [("POST", "/api/login/qr")]
    assert body["qr"]["url"] == "https://vm.tiktok.com/new/"
    assert body["qr"]["image"].startswith("data:image/svg+xml")


def test_pedir_qr_sem_resposta_do_robo_erro_visivel(tmp_path, monkeypatch):
    import asyncio, json
    from aiohttp import web
    mod, a, log = _adapter_with_log(tmp_path, monkeypatch, "sem qr\n")

    async def fake_relttk(method, path, payload=None):
        raise web.HTTPBadGateway(text='{"error":"relttk"}',
                                 content_type="application/json")
    a.relttk = fake_relttk
    resp = asyncio.run(a.qr(None))
    assert resp.status == 502
    assert "Pedir QR de novo" in json.loads(resp.body)["message"]


def test_pedir_qr_timeout_erro_visivel(tmp_path, monkeypatch):
    import asyncio, json
    mod, a, log = _adapter_with_log(tmp_path, monkeypatch, "sem qr\n")
    monkeypatch.setattr(mod, "QR_WAIT_SECONDS", 1)

    async def fake_relttk(method, path, payload=None):
        return {"ok": True, "state": "qr"}
    a.relttk = fake_relttk
    resp = asyncio.run(a.qr(None))
    assert resp.status == 502
    assert "não apareceu" in json.loads(resp.body)["message"]
