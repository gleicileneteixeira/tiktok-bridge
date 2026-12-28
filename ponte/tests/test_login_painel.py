"""Login do painel por usuário/senha (admin/adminadmin por padrão).

Cobre: tela de login no lugar do pedido de token, cookie de 30 dias
HttpOnly, sessão abrindo status/Caixinha/QR, logout, credenciais
erradas, troca por env e compatibilidade com token/Bearer e com a
Caixinha avulsa (cookie compartilhado entre subdomínios).
"""

import http.client
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.caixinha import (Handler as CaixinhaHandler,  # noqa: E402
                          panel_login_cookie_header, panel_login_cookie_ok,
                          panel_login_valid,
                          panel_logout_cookie_headers, safe_next_path)
from app.config import Config, panel_credentials  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

TOKEN = "segredo-teste-login"


def _cookies(headers_list):
    return [v for k, v in headers_list if k.lower() == "set-cookie"]


def _pair(cookie):
    return cookie.split(";", 1)[0]


class TestCredenciaisECookie(unittest.TestCase):
    def test_padrao_documentado_admin_adminadmin(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(panel_credentials(), ("admin", "adminadmin"))

    def test_env_troca_credenciais(self):
        env = {"PANEL_LOGIN_USER": "gleicilene",
               "PANEL_LOGIN_PASSWORD": "outra-senha"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(panel_credentials(), ("gleicilene", "outra-senha"))

    def test_confere_usuario_e_senha(self):
        self.assertTrue(panel_login_valid("admin", "adminadmin",
                                          "admin", "adminadmin"))
        self.assertFalse(panel_login_valid("admin", "errada",
                                           "admin", "adminadmin"))
        self.assertFalse(panel_login_valid("outro", "adminadmin",
                                           "admin", "adminadmin"))
        self.assertFalse(panel_login_valid("", "", "admin", "adminadmin"))

    def test_cookie_trinta_dias_http_only_e_domain_compartilhado(self):
        header = panel_login_cookie_header(
            TOKEN, "tiktok-casa.bigcreditos.com.br", "https")
        self.assertIn("ponte_login=", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)
        self.assertIn(f"Max-Age={30 * 24 * 3600}", header)
        self.assertIn("Domain=.bigcreditos.com.br", header)
        self.assertIn("Secure", header)
        pair = _pair(header)
        self.assertTrue(panel_login_cookie_ok(pair, TOKEN))
        self.assertFalse(panel_login_cookie_ok(pair, "outro-token"))
        self.assertFalse(panel_login_cookie_ok(
            "ponte_login=lixo", TOKEN))
        # Trocar a senha/usuário invalida sessões antigas.
        self.assertFalse(panel_login_cookie_ok(
            pair, TOKEN, user="admin", password="senha-nova"))

    def test_logout_apaga_login_e_cookies_antigos(self):
        headers = panel_logout_cookie_headers(
            TOKEN, "tiktok-casa.bigcreditos.com.br", "https")
        names = [h.split("=", 1)[0] for h in headers]
        self.assertEqual(names, ["ponte_login", "ponte_status",
                                 "caixinha_auth"])
        for header in headers:
            self.assertIn("Max-Age=0", header)
            self.assertIn("Domain=.bigcreditos.com.br", header)

    def test_next_so_aceita_caminho_interno(self):
        self.assertEqual(safe_next_path("/caixinha?aba=dms"),
                         "/caixinha?aba=dms")
        self.assertEqual(safe_next_path("https://evil.example/"), "/")
        self.assertEqual(safe_next_path("//evil.example/"), "/")
        self.assertEqual(safe_next_path("/\\evil"), "/")


class TestLoginNaPonte(unittest.TestCase):
    def _server(self, extra_env=None):
        values = {
            "TIKSOCKET_TOKEN": "token-teste",
            "CHATWOOT_URL": "http://127.0.0.1:9",
            "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
            "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
            "BRIDGE_STATUS_TOKEN": TOKEN,
            "BRIDGE_HOST": "127.0.0.1",
            "BRIDGE_PORT": "0",
            "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        }
        values.update(extra_env or {})
        config = Config(values)
        tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
        tiktok.login_state.return_value = {
            "state": "open", "profile": {"username": "gleicy.cnh"}}
        service = BridgeService(
            config, Store(config.sqlite_path), tiktok, chatwoot)
        service.guard.mark_authenticated_read(process="teste")
        server = BridgeHTTPServer(config, service).build_server()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.stop)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def _request(self, server, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, response.getheaders(), data)
        conn.close()
        return result

    def _login(self, server, user="admin", password="adminadmin",
               next_path="/", extra_headers=None):
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            **(extra_headers or {}),
        }
        body = urlencode({"usuario": user, "senha": password,
                          "next": next_path})
        return self._request(server, "POST", "/entrar", headers=headers,
                             body=body)

    def test_pagina_sem_login_vira_tela_de_login_401(self):
        server = self._server()
        status, _, body = self._request(server, "GET", "/")
        text = body.decode()
        self.assertEqual(status, 401)
        self.assertIn("Não autorizado", text)
        self.assertIn("name='usuario'", text)
        self.assertIn("name='senha'", text)
        self.assertIn("action='/entrar'", text)
        status, _, body = self._request(server, "GET", "/caixinha")
        self.assertEqual(status, 401)
        self.assertIn("name='usuario'", body.decode())

    def test_login_certo_grava_cookie_e_abre_paineis(self):
        server = self._server()
        status, headers, _ = self._login(
            server, next_path="/caixinha?aba=dms",
            extra_headers={"Host": "tiktok-casa.bigcreditos.com.br",
                           "X-Forwarded-Proto": "https"})
        self.assertEqual(status, 303)
        self.assertEqual(dict(headers).get("Location"), "/caixinha?aba=dms")
        cookies = _cookies(headers)
        self.assertEqual(len(cookies), 1)
        cookie = cookies[0]
        self.assertIn("ponte_login=", cookie)
        self.assertIn("Domain=.bigcreditos.com.br", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn(f"Max-Age={30 * 24 * 3600}", cookie)
        pair = _pair(cookie)
        status, _, body = self._request(server, "GET", "/",
                                        headers={"Cookie": pair})
        self.assertEqual(status, 200)
        self.assertIn("Conectado", body.decode())
        self.assertNotIn("name='senha'", body.decode())
        status, _, body = self._request(server, "GET", "/caixinha",
                                        headers={"Cookie": pair})
        self.assertEqual(status, 200)
        status, _, _ = self._request(
            server, "POST", "/login/qr",
            headers={"Cookie": pair,
                     "Content-Type": "application/x-www-form-urlencoded"},
            body=b"")
        self.assertNotEqual(status, 401)

    def test_login_errado_401_sem_cookie(self):
        server = self._server()
        status, headers, body = self._login(server, password="errada")
        self.assertEqual(status, 401)
        self.assertEqual(_cookies(headers), [])
        self.assertIn("incorretos", body.decode())
        status, headers, _ = self._login(server, user="outro")
        self.assertEqual(status, 401)
        self.assertEqual(_cookies(headers), [])

    def test_logout_apaga_cookie_e_volta_a_pedir_login(self):
        server = self._server()
        _, headers, _ = self._login(server)
        pair = _pair(_cookies(headers)[0])
        status, headers, _ = self._request(
            server, "POST", "/sair", headers={"Cookie": pair}, body=b"")
        self.assertEqual(status, 303)
        self.assertEqual(dict(headers).get("Location"), "/entrar")
        cleared = _cookies(headers)
        self.assertTrue(any(c.startswith("ponte_login=;") and "Max-Age=0" in c
                            for c in cleared))
        status, _, body = self._request(server, "GET", "/")
        self.assertEqual(status, 401)
        self.assertIn("name='usuario'", body.decode())

    def test_token_e_bearer_continuam_funcionando(self):
        server = self._server()
        status, headers, _ = self._request(
            server, "GET", f"/?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertTrue(any(c.startswith("ponte_status=")
                            for c in _cookies(headers)))
        status, _, _ = self._request(
            server, "GET", "/caixinha",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)

    def test_credenciais_configuradas_no_env(self):
        server = self._server({"PANEL_LOGIN_USER": "gleicilene",
                               "PANEL_LOGIN_PASSWORD": "Gleice@2026"})
        status, _, _ = self._login(server)
        self.assertEqual(status, 401)
        status, headers, _ = self._login(
            server, user="gleicilene", password="Gleice@2026")
        self.assertEqual(status, 303)
        self.assertTrue(_cookies(headers))


class TestLoginNaCaixinhaAvulsa(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(
            os.environ,
            {"CAIXINHA_TOKEN": TOKEN, "PANEL_LOGIN_USER": "admin",
             "PANEL_LOGIN_PASSWORD": "adminadmin"},
            clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("BRIDGE_STATUS_TOKEN", None)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), CaixinhaHandler)
        self.server.daemon_threads = True
        thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, response.getheaders(), data)
        conn.close()
        return result

    def test_caixinha_mostra_login_e_aceita_sessao(self):
        status, _, body = self._request("GET", "/")
        self.assertEqual(status, 401)
        text = body.decode()
        self.assertIn("Não autorizado", text)
        self.assertIn("action='/entrar'", text)
        status, headers, _ = self._request(
            "POST", "/entrar",
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Host": "caixinha.bigcreditos.com.br",
                     "X-Forwarded-Proto": "https"},
            body=urlencode({"usuario": "admin", "senha": "adminadmin",
                            "next": "/"}))
        self.assertEqual(status, 303)
        self.assertEqual(dict(headers).get("Location"), "/")
        cookies = _cookies(headers)
        self.assertEqual(len(cookies), 1)
        self.assertIn("Domain=.bigcreditos.com.br", cookies[0])
        pair = _pair(cookies[0])
        status, _, _ = self._request(
            "GET", "/api/eventos?since=0", headers={"Cookie": pair})
        self.assertEqual(status, 200)
        # A sessão da Caixinha também abre a ponte (cookie compartilhado).
        status, headers, _ = self._request(
            "POST", "/sair", headers={"Cookie": pair}, body=b"")
        self.assertEqual(status, 303)
        self.assertTrue(any(c.startswith("ponte_login=;") and "Max-Age=0" in c
                            for c in _cookies(headers)))

    def test_caixinha_recusa_senha_errada(self):
        status, headers, body = self._request(
            "POST", "/entrar",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=urlencode({"usuario": "admin", "senha": "errada"}))
        self.assertEqual(status, 401)
        self.assertEqual(_cookies(headers), [])
        self.assertIn("incorretos", body.decode())


if __name__ == "__main__":
    unittest.main()
