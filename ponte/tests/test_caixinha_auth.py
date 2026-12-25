"""Testes da caixinha unificada: mesma ponte, mesmo cliente e autenticação."""

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import caixinha  # noqa: E402
from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

TOKEN = "segredo"


class TestCaixinhaUnificada(unittest.TestCase):
    def setUp(self):
        config = Config({
            "TIKSOCKET_TOKEN": "token-teste",
            "CHATWOOT_URL": "http://127.0.0.1:9",
            "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
            "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
            "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
            "BRIDGE_STATUS_TOKEN": TOKEN,
            "BRIDGE_HOST": "127.0.0.1",
            "BRIDGE_PORT": "0",
            "COMMENT_POLL_SECONDS": "300",
        })
        self.tiktok, self.chatwoot = mock.MagicMock(), mock.MagicMock()
        self.tiktok.login_state.return_value = {
            "state": "open", "status": "ok",
            "profile": {"username": "gleicy.cnh"},
        }
        self.tiktok.chats.return_value = []
        self.tiktok.messages.return_value = []
        self.tiktok.send_message.return_value = {"id": "1"}
        self.chatwoot.ensure_conversation.return_value = 7
        self.chatwoot.create_message.return_value = {"id": 99}
        self.service = BridgeService(
            config, Store(config.sqlite_path), self.tiktok, self.chatwoot
        )
        self.server = BridgeHTTPServer(config, self.service).build_server()
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=5
        )
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def _cookie(self):
        status, headers, _ = self._request("GET", f"/caixinha?token={TOKEN}")
        self.assertEqual(status, 303)
        return headers.get("Set-Cookie", "").split(";", 1)[0]

    def test_sem_token_exige_autenticacao(self):
        self.assertEqual(self._request("GET", "/caixinha")[0], 401)
        status, _, body = self._request("GET", "/caixinha/api/eventos?since=0")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["error"], "unauthorized")
        status, _, body = self._request(
            "POST",
            "/caixinha/api/enviar-dm",
            headers={"Content-Type": "application/json"},
            body=b'{"chat_id":"1","text":"oi"}',
        )
        self.assertEqual(status, 401)
        self.assertFalse(json.loads(body)["ok"])

    def test_token_na_url_troca_por_cookie(self):
        status, headers, _ = self._request("GET", f"/caixinha?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/caixinha")
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("ponte_status=", cookie)
        self.assertIn("HttpOnly", cookie)

        status, _, body = self._request(
            "GET",
            "/caixinha",
            headers={"Cookie": cookie.split(";", 1)[0]},
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Caixinha", body)
        self.assertIn(b"gleicy.cnh", body)
        self.assertNotIn(TOKEN.encode(), body)
        self.tiktok.chats.assert_called()

        status, _, body = self._request(
            "GET",
            "/caixinha/api/eventos?since=0",
            headers={"Cookie": cookie.split(";", 1)[0]},
        )
        self.assertEqual(status, 200)
        self.assertIn("eventos", json.loads(body))

    def test_bearer_token_libera_api_e_envia_pelo_mesmo_cliente(self):
        status, _, body = self._request(
            "GET",
            "/caixinha/api/eventos?since=0",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["eventos"], [])

        status, _, body = self._request(
            "POST",
            "/caixinha/api/enviar-dm",
            headers={
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
            body=b'{"chat_id":"0:1:2:3","text":"Oi"}',
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.tiktok.send_message.assert_called_once()
        self.assertEqual(self.tiktok.send_message.call_args[0][:2], ("0:1:2:3", "Oi"))
        self.assertEqual(self.service.counters["enviada"], 1)

    def test_health_nao_exige_token(self):
        status, _, body = self._request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok"})

    def test_host_da_caixinha_redireciona_para_rota_unificada(self):
        status, headers, _ = self._request(
            "GET", "/", headers={"Host": "caixinha.bigcreditos.com.br"}
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/caixinha")

    def test_comentarios_desligados_nao_consultam_tiktok(self):
        status, _, body = self._request(
            "GET",
            "/caixinha/comentarios",
            headers={"Cookie": self._cookie()},
        )
        self.assertEqual(status, 200, body.decode("utf-8", "replace")[:500])
        self.assertIn("Comentários desligados".encode(), body)
        self.tiktok.user_posts.assert_not_called()
        self.tiktok.post_comments.assert_not_called()

    def test_evento_do_listener_unico_alimenta_popup(self):
        self.service.handle_event("messages.upsert", {
            "chat": {"id": "0:1:2:3", "name": "Maria"},
            "messages": [{
                "id": "m1", "chat_id": "0:1:2:3",
                "text": "Oi", "from_me": False,
            }],
        })
        self.service.handle_event("messages.upsert", {
            "chat": {"id": "0:1:2:3", "name": "Maria"},
            "messages": [{
                "id": "m1", "chat_id": "0:1:2:3",
                "text": "Oi", "from_me": False,
            }],
        })
        _, eventos = self.service.dm_inbox.since(0)
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0]["text"], "Oi")
        self.assertEqual(eventos[0]["chat_name"], "Maria")

    def test_caixinha_nao_tem_processo_cliente_ou_listener_proprio(self):
        for nome in ("Handler", "LocalUI", "main", "_event_listener", "_client"):
            self.assertFalse(hasattr(caixinha, nome), nome)


if __name__ == "__main__":
    unittest.main()
