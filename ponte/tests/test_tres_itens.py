"""Tres itens juntados (mock/localhost, sem rede externa).

SIMULADO: sessao/recarga sao mocks; patch do TikSocket e conferido
como arquivo, nao aplicado (build nao testado).
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

TOKEN = "token-status-teste"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "BRIDGE_STATUS_TOKEN": TOKEN,
        "COMMENT_POLL_SECONDS": "300",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.login_state.return_value = {"state": "qr", "status": "waiting"}
    return BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot), tiktok


class LoggedOut(Exception):
    code = "logged_out"


class TestReload(unittest.TestCase):
    def test_reload_prova_antes_de_conectar(self):
        service, tiktok = _service()
        tiktok.reload_session.return_value = {"connected": True}
        tiktok.chats.return_value = []
        result = service.reload_session(manual=True)
        self.assertTrue(result["probe_ok"])
        self.assertEqual(service.status_text(), "Conectado")

    def test_reload_sem_prova_nao_conecta(self):
        service, tiktok = _service()
        tiktok.reload_session.return_value = {"connected": True}
        tiktok.chats.side_effect = LoggedOut("logged_out")
        result = service.reload_session(manual=True)
        self.assertFalse(result["probe_ok"])
        self.assertEqual(service.status_text(), "Desconectado")

    def test_parado_sem_manual_nao_consulta(self):
        service, tiktok = _service()
        tiktok.chats.side_effect = LoggedOut("logged_out")
        service.resync()
        result = service.reload_session()  # nao manual
        self.assertFalse(result["reloaded"])
        tiktok.reload_session.assert_not_called()


class TestLoginSemTokenNaUrl(unittest.TestCase):
    def _start(self):
        service, tiktok = _service()
        sock = socket.socket(); sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]; sock.close()
        server = BridgeHTTPServer(service.config, service).build_server()
        # build_server usa config host/port; forca porta livre via socket do servidor
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown); self.addCleanup(server.server_close)
        return service, server.server_address[1]

    def _http(self, port, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse(); data = resp.read()
        result = (resp.status, dict(resp.getheaders()), data); conn.close()
        return result

    def test_login_troca_cookie_e_token_some(self):
        _, port = self._start()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/entrar",
                     body=b"usuario=admin&senha=adminadmin&next=%2F",
                     headers={"Content-Type":
                              "application/x-www-form-urlencoded"})
        resp = conn.getresponse(); resp.read()
        headers = dict(resp.getheaders()); conn.close()
        self.assertEqual(resp.status, 303)
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn("HttpOnly", headers.get("Set-Cookie", ""))
        cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
        status, _, data = self._http(port, "GET", "/", {"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertNotIn(TOKEN.encode(), data)
        self.assertNotIn(b"token=", data)

    def test_sem_login_cai_na_tela_de_entrar(self):
        _, port = self._start()
        status, headers, _ = self._http(port, "GET", "/?token=errado")
        self.assertEqual(status, 303)
        self.assertTrue(headers.get("Location", "").startswith("/entrar"))
        status, headers, _ = self._http(port, "GET", "/")
        self.assertEqual(status, 303)
        self.assertTrue(headers.get("Location", "").startswith("/entrar"))
        self.assertEqual(self._http(port, "GET", f"/login?token={TOKEN}")[0], 401)

    def test_reload_endpoint_bearer_manual(self):
        service, port = self._start()
        service.tiktok.reload_session.return_value = {"connected": True}
        service.tiktok.chats.return_value = []
        status, _, data = self._http(
            port, "POST", "/session/reload",
            {"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(data)["probe_ok"])
        status, _, _ = self._http(port, "POST", "/session/reload")
        self.assertEqual(status, 401)


class TestPatchLogs(unittest.TestCase):
    def test_patch_0002_e_dockerfile(self):
        patch = os.path.join(ROOT, "tiksocket", "patches",
                             "0002-instrumentacao-recarga-sessao.patch")
        with open(patch, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("session_saved=yes", text)
        self.assertIn("/session/reload", text)
        with open(os.path.join(ROOT, "tiksocket", "Dockerfile"),
                  encoding="utf-8") as fh:
            docker = fh.read()
        self.assertIn("0001-codigo-verificacao.patch", docker)
        self.assertIn("0002-instrumentacao-recarga-sessao.patch", docker)


if __name__ == "__main__":
    unittest.main()
