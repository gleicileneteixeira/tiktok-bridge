"""Testes da autenticação da caixinha publicada atrás do Traefik."""

import http.client
import json
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.caixinha import Handler  # noqa: E402


class TestCaixinhaAuth(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def test_sem_login_cai_na_tela_de_entrar(self):
        with mock.patch.dict(os.environ, {"CAIXINHA_TOKEN": "segredo"}):
            status, headers, _ = self._request("GET", "/")
            self.assertEqual(status, 303)
            self.assertTrue(headers.get("Location", "").startswith("/entrar"))
            status, _, body = self._request("GET", "/api/eventos?since=0")
            self.assertEqual(status, 401)
            self.assertEqual(json.loads(body)["error"], "unauthorized")
            status, _, body = self._request(
                "POST",
                "/api/enviar-dm",
                headers={"Content-Type": "application/json"},
                body=b'{"chat_id":"1","text":"oi"}',
            )
            self.assertEqual(status, 401)
            self.assertFalse(json.loads(body)["ok"])

    def test_login_usuario_senha_troca_por_cookie(self):
        with mock.patch.dict(os.environ, {"CAIXINHA_TOKEN": "segredo"}):
            os.environ.pop("BRIDGE_PANEL_USER", None)
            os.environ.pop("BRIDGE_PANEL_PASSWORD", None)
            # Link antigo com token não entra mais: cai no login.
            status, headers, _ = self._request("GET", "/?token=segredo")
            self.assertEqual(status, 303)
            self.assertTrue(headers.get("Location", "").startswith("/entrar"))
            status, headers, _ = self._request(
                "POST", "/entrar",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                body=b"usuario=admin&senha=adminadmin&next=%2F")
            self.assertEqual(status, 303)
            self.assertEqual(headers.get("Location"), "/")
            cookie = headers.get("Set-Cookie", "")
            self.assertIn("HttpOnly", cookie)
            status, _, body = self._request(
                "GET", "/api/eventos?since=0",
                headers={"Cookie": cookie.split(";", 1)[0]})
            self.assertEqual(status, 200)
            self.assertIn("eventos", json.loads(body))

    def test_bearer_token_libera_api(self):
        with mock.patch.dict(os.environ, {"CAIXINHA_TOKEN": "segredo"}):
            status, _, body = self._request(
                "GET",
                "/api/eventos?since=0",
                headers={"Authorization": "Bearer segredo"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["eventos"], [])

    def test_health_nao_exige_token(self):
        with mock.patch.dict(os.environ, {"CAIXINHA_TOKEN": "segredo"}):
            status, _, body = self._request("GET", "/health")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"status": "ok"})

    def test_sem_token_configurado_mantem_uso_local(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CAIXINHA_TOKEN", None)
            os.environ.pop("BRIDGE_STATUS_TOKEN", None)
            status, _, body = self._request("GET", "/api/eventos?since=0")
            self.assertEqual(status, 200)
            self.assertIn("eventos", json.loads(body))


if __name__ == "__main__":
    unittest.main()
