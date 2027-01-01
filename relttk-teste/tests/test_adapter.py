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


def test_verify_prompt_email_codigo_e_erro_ptbr():
    from adapter import verify_prompt
    prompt = verify_prompt({
        "waiting": "resend", "needs_code": True,
        "error": "You have reached the maximum number of attempts. Try again later.",
        "buttons": [{"i": 0, "type": "email", "label": "email to g***@x.com",
                     "info": "g***@x.com"}]})
    assert prompt["needs_code"] is True
    assert prompt["buttons"][0]["label"] == "Email g***@x.com"
    assert any("excesso de tentativas" in line for line in prompt["lines"])
    assert any("Enviar código" in line for line in prompt["lines"])


def test_login_verify_mostra_prompt_sem_qr():
    import asyncio, json
    from adapter import Adapter
    a = Adapter()

    async def fake_relttk(method, path, payload=None):
        assert path == "/api/login/state"
        return {"state": "verify", "verify": {
            "waiting": "code", "needs_code": True, "sent_to": "g***@x.com",
            "buttons": [{"i": 0, "type": "email", "info": "g***@x.com"}]}}
    a.relttk = fake_relttk
    resp = asyncio.run(a.login(None))
    body = json.loads(resp.body)
    assert body["state"] == "verify"
    assert body["prompt"]["needs_code"] is True
    assert "Código enviado para g***@x.com" in body["message"]


def test_submit_code_nao_ecoa_codigo():
    import asyncio, json
    from adapter import Adapter
    a = Adapter()
    calls = []

    async def fake_relttk(method, path, payload=None):
        calls.append((method, path, payload))
        return {"ok": True, "state": "verify", "outcome": "unknown"}
    a.relttk = fake_relttk

    class Req:
        async def json(self):
            return {"code": "123456"}
    resp = asyncio.run(a.submit_code(Req()))
    body = json.loads(resp.body)
    assert calls == [("POST", "/api/login/code", {"code": "123456"})]
    assert body["code_typed"] is True and body["clicked"] is True
    assert "123456" not in resp.body.decode()


def test_tap_vira_enviar_codigo_por_email():
    import asyncio, json
    from adapter import Adapter
    a = Adapter()
    calls = []

    async def fake_relttk(method, path, payload=None):
        calls.append((method, path))
        return {"ok": True}
    a.relttk = fake_relttk
    resp = asyncio.run(a.tap(None))
    assert resp.status == 200
    assert calls == [("POST", "/api/login/email")]


def test_tap_sem_verificacao_erro_visivel():
    import asyncio, json
    from aiohttp import web
    from adapter import Adapter
    a = Adapter()

    async def fake_relttk(method, path, payload=None):
        raise web.HTTPBadGateway(
            text='{"error": "relttk", "message": "no email verification is waiting"}',
            content_type="application/json")
    a.relttk = fake_relttk
    resp = asyncio.run(a.tap(None))
    assert resp.status == 502
    assert "não está aguardando verificação" in json.loads(resp.body)["message"]


def test_excluir_sessao_gera_qr_novo(tmp_path, monkeypatch):
    import asyncio, json
    mod, a, log = _adapter_with_log(
        tmp_path, monkeypatch,
        "open this link on your phone: https://vm.tiktok.com/old/\n")
    calls = []

    async def fake_relttk(method, path, payload=None):
        calls.append((method, path))
        with open(log, "a") as f:
            f.write("open this link on your phone: https://vm.tiktok.com/new/\n")
        return {"ok": True, "state": "qr", "deleted": 1}
    a.relttk = fake_relttk
    resp = asyncio.run(a.delete_session(None))
    body = json.loads(resp.body)
    assert resp.status == 200
    assert calls == [("POST", "/api/login/delete-session")]
    assert "Sessão excluída" in body["message"]
    assert body["qr"]["url"] == "https://vm.tiktok.com/new/"


def test_excluir_sessao_falha_erro_ptbr(tmp_path, monkeypatch):
    import asyncio, json
    mod, a, log = _adapter_with_log(tmp_path, monkeypatch, "sem qr\n")

    async def fake_relttk(method, path, payload=None):
        raise RuntimeError("boom")
    a.relttk = fake_relttk
    resp = asyncio.run(a.delete_session(None))
    assert resp.status == 502
    assert "excluir a sessão" in json.loads(resp.body)["message"]


def test_verify_prompt_limite_frequencia_ptbr_sem_reenviar_sozinho():
    from adapter import verify_prompt
    prompt = verify_prompt({
        "waiting": "resend", "rate_limited": True,
        "error": "You are accessing too frequently. Try again later.",
        "buttons": []})
    assert prompt["rate_limited"] is True
    assert any("limite de frequência" in line for line in prompt["lines"])
    assert any("sem tocar de novo" in line for line in prompt["lines"])
    assert any("Nenhum código é reenviado sozinho" in line
               for line in prompt["lines"])


def test_sem_sessao_vira_logged_out_para_ponte_parar():
    import asyncio, json
    from aiohttp import web
    from adapter import Adapter
    a = Adapter()

    async def fake_relttk(method, path, payload=None):
        raise web.HTTPBadGateway(
            text=json.dumps({"error": "relttk", "message":
                             "{'ok': False, 'error': 'no session is running'}"}),
            content_type="application/json")
    a.relttk = fake_relttk
    try:
        asyncio.run(a.chats(None))
        raise AssertionError("devia levantar logged_out")
    except web.HTTPUnauthorized as exc:
        assert json.loads(exc.text)["error"] == "logged_out"
