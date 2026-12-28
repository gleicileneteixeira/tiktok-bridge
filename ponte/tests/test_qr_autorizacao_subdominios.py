"""QR sem pedir login de novo ao trocar de subdomínio/painel.

Caso relatado: entrar num painel e clicar Login/QR caía em
"Não autorizado", porque o cookie era host-only, com nome/valor
diferentes dos da ponte (tiktok-casa/tiktok-ponte). Correção: login
usuário/senha grava os dois cookies com Domain compartilhado entre
subdomínios, aceitos pelos dois painéis. Sem rede, sem segredo real.
"""
import http.client
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import panel_auth  # noqa: E402
from app.caixinha import (Handler as CaixinhaHandler,  # noqa: E402
                          auth_cookie_headers, auth_cookie_ok)
from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

TOKEN = "segredo-teste"
SECRET = panel_auth.cookie_secret(TOKEN)


def _cookies(headers_list):
    return [v for k, v in headers_list if k.lower() == "set-cookie"]


def _pair(cookie):
    return cookie.split(";", 1)[0]


class TestCookieCompartilhado(unittest.TestCase):
    def test_subdominio_grava_domain_path_e_os_dois_nomes(self):
        cookies = auth_cookie_headers(
            SECRET, "caixinha.bigcreditos.com.br", "https")
        self.assertEqual(len(cookies), 2)
        joined = " | ".join(cookies)
        self.assertIn("ponte_status=", joined)
        self.assertIn("caixinha_auth=", joined)
        for cookie in cookies:
            self.assertIn("Path=/", cookie)
            self.assertIn("Domain=.bigcreditos.com.br", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("Secure", cookie)

    def test_localhost_sem_domain_sem_secure(self):
        for cookie in auth_cookie_headers(SECRET, "localhost:8080", ""):
            self.assertNotIn("Domain=", cookie)
            self.assertNotIn("Secure", cookie)
            self.assertIn("Path=/", cookie)

    def test_aceita_cookie_do_outro_painel_e_recusa_token_errado(self):
        cookies = auth_cookie_headers(
            SECRET, "tiktok-casa.bigcreditos.com.br", "https")
        for cookie in cookies:
            self.assertTrue(auth_cookie_ok(_pair(cookie), SECRET))
            self.assertFalse(auth_cookie_ok(_pair(cookie), "outro-token"))
        self.assertFalse(auth_cookie_ok("", SECRET))
        self.assertFalse(auth_cookie_ok("ponte_status=lixo", SECRET))


class TestCaixinhaAceitaCookieDaPonte(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), CaixinhaHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _request(self, path, headers=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=5)
        conn.request("GET", path, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, response.getheaders(), data)
        conn.close()
        return result

    def test_login_grava_os_dois_e_ambos_abrem(self):
        with mock.patch.dict(os.environ, {"BRIDGE_STATUS_TOKEN": TOKEN},
                             clear=False):
            os.environ.pop("CAIXINHA_TOKEN", None)
            os.environ.pop("BRIDGE_PANEL_USER", None)
            os.environ.pop("BRIDGE_PANEL_PASSWORD", None)
            conn = http.client.HTTPConnection(
                "127.0.0.1", self.server.server_port, timeout=5)
            conn.request(
                "POST", "/entrar",
                body=b"usuario=admin&senha=adminadmin&next=%2F",
                headers={"Host": "caixinha.bigcreditos.com.br",
                         "X-Forwarded-Proto": "https",
                         "Content-Type":
                         "application/x-www-form-urlencoded"})
            response = conn.getresponse(); response.read()
            headers = response.getheaders(); status = response.status
            conn.close()
            self.assertEqual(status, 303)
            cookies = _cookies(headers)
            self.assertEqual(len(cookies), 2)
            for cookie in cookies:
                self.assertIn("Domain=.bigcreditos.com.br", cookie)
                status, _, _ = self._request(
                    "/api/eventos?since=0",
                    headers={"Cookie": _pair(cookie)})
                self.assertEqual(status, 200, cookie.split("=", 1)[0])


class TestPonteAceitaCookieDaCaixinhaNoQR(unittest.TestCase):
    def _http(self):
        config = Config({
            "TIKSOCKET_TOKEN": "token-teste",
            "CHATWOOT_URL": "http://127.0.0.1:9",
            "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
            "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
            "BRIDGE_STATUS_TOKEN": TOKEN,
            "BRIDGE_HOST": "127.0.0.1",
            "BRIDGE_PORT": "0",
            "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        })
        tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
        tiktok.login_state.return_value = {
            "state": "open", "profile": {"username": "gleicy.cnh"}}
        tiktok.request_qr.return_value = {"state": "qr"}
        service = BridgeService(
            config, Store(config.sqlite_path), tiktok, chatwoot)
        service.guard.mark_authenticated_read(process="teste")
        server = BridgeHTTPServer(config, service).build_server()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, service, tiktok

    def _request(self, server, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, response.getheaders(), data)
        conn.close()
        return result

    def test_cookie_caixinha_abre_principal_e_pede_qr(self):
        server, service, tiktok = self._http()
        try:
            # Como se tivesse logado na caixinha: só o cookie
            # caixinha_auth (Domain compartilhado) chega aqui.
            caixinha_cookie = _pair(auth_cookie_headers(
                SECRET, "caixinha.bigcreditos.com.br", "https")[1])
            self.assertTrue(caixinha_cookie.startswith("caixinha_auth="))
            status, _, body = self._request(
                server, "GET", "/",
                headers={"Host": "tiktok-casa.bigcreditos.com.br",
                         "Cookie": caixinha_cookie})
            self.assertEqual(status, 200)
            self.assertNotIn("Não autorizado", body.decode())
            status, _, _ = self._request(
                server, "POST", "/login/qr",
                headers={"Host": "tiktok-casa.bigcreditos.com.br",
                         "Cookie": caixinha_cookie,
                         "Content-Type": "application/x-www-form-urlencoded"},
                body=b"")
            self.assertNotEqual(status, 401)
            tiktok.request_qr.assert_called()
            # Sem cookie cai na tela de entrar (não abriu geral).
            status, headers, _ = self._request(server, "GET", "/")
            self.assertEqual(status, 303)
            self.assertTrue(dict(headers).get(
                "Location", "").startswith("/entrar"))
        finally:
            server.shutdown()
            server.server_close()
            service.stop()

    def test_login_na_ponte_grava_domain_compartilhado(self):
        server, service, _ = self._http()
        try:
            status, headers, _ = self._request(
                server, "POST", "/entrar",
                headers={"Host": "tiktok-casa.bigcreditos.com.br",
                         "X-Forwarded-Proto": "https",
                         "Content-Type":
                         "application/x-www-form-urlencoded"},
                body=b"usuario=admin&senha=adminadmin"
                     b"&next=%2Fcaixinha")
            self.assertEqual(status, 303)
            cookies = _cookies(headers)
            self.assertEqual(len(cookies), 2)
            for cookie in cookies:
                self.assertIn("Domain=.bigcreditos.com.br", cookie)
                self.assertIn("Path=/", cookie)
        finally:
            server.shutdown()
            server.server_close()
            service.stop()


if __name__ == "__main__":
    unittest.main()
