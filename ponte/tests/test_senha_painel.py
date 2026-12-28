"""Troca de usuário/senha do painel em Configurações -> Acesso ao painel.

Cobre: cartão com usuário/senha/token mascarados e olhinho, aviso de
redefinição embaixo do formulário, validações, nova senha valendo no
login e como token (?token= e Bearer), token longo interno preservado,
invalidação da sessão antiga e persistência no SQLite após recriar o
serviço.
"""

import http.client
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import unquote_plus, urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

TOKEN = "segredo-teste-senha"


def _cookies(headers_list):
    return [v for k, v in headers_list if k.lower() == "set-cookie"]


def _pair(cookie):
    return cookie.split(";", 1)[0]


class TestTrocaSenhaPainel(unittest.TestCase):
    def _start(self, data_dir=None):
        values = {
            "TIKSOCKET_TOKEN": "token-teste",
            "CHATWOOT_URL": "http://127.0.0.1:9",
            "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
            "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
            "BRIDGE_STATUS_TOKEN": TOKEN,
            "BRIDGE_HOST": "127.0.0.1",
            "BRIDGE_PORT": "0",
            "BRIDGE_DATA_DIR": data_dir or tempfile.mkdtemp(),
        }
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
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        self.addCleanup(service.stop)
        return service, server

    def _request(self, server, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, response.getheaders(), data)
        conn.close()
        return result

    def _login(self, server, user="admin", password="adminadmin"):
        status, headers, body = self._request(
            server, "POST", "/entrar",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=urlencode({"usuario": user, "senha": password,
                            "next": "/"}))
        return status, headers, body

    def _change(self, server, cookie=None, user="admin",
                new_password="NovaSenha2026", confirm=None,
                voltar="/caixinha?aba=configuracoes"):
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
        }
        if cookie:
            headers["Cookie"] = cookie
        if confirm is None:
            confirm = new_password
        body = urlencode({
            "usuario": user,
            "nova_senha": new_password,
            "confirmar_senha": confirm,
            "voltar": voltar,
        })
        return self._request(
            server, "POST", "/caixinha/senha", headers=headers, body=body)

    def test_cartao_acesso_tem_olhinhos_e_aviso_embaixo_do_formulario(self):
        _, server = self._start()
        status, headers, _ = self._login(server)
        self.assertEqual(status, 303)
        cookie = _pair(_cookies(headers)[0])
        status, _, body = self._request(
            server, "GET", "/caixinha?aba=configuracoes",
            headers={"Cookie": cookie})
        page = body.decode()
        self.assertEqual(status, 200)
        self.assertIn("Acesso ao painel", page)
        self.assertIn("id='acesso-painel'", page)
        self.assertIn("value='admin'", page)
        self.assertIn("value='adminadmin'", page)
        self.assertIn("id='painel-senha-atual'", page)
        self.assertIn("id='painel-token-atual'", page)
        self.assertIn("data-eye='painel-senha-atual'", page)
        self.assertIn("data-eye='painel-token-atual'", page)
        self.assertIn("aria-label='Mostrar senha'", page)
        self.assertIn("aria-label='Mostrar token'", page)
        self.assertIn("action='/caixinha/senha'", page)
        self.assertIn("name='nova_senha'", page)
        self.assertIn("name='confirmar_senha'", page)
        self.assertIn("input.type = show ? 'text' : 'password'", page)

        status, headers, _ = self._change(
            server, cookie, user="gleicilene", new_password="NovaSenha2026")
        self.assertEqual(status, 303)
        location = dict(headers).get("Location")
        self.assertIn("aviso=", unquote_plus(location))
        self.assertIn("Usuário e senha redefinidos", unquote_plus(location))
        new_cookie = _pair(_cookies(headers)[0])
        status, _, body = self._request(
            server, "GET", location, headers={"Cookie": new_cookie})
        page = body.decode()
        self.assertEqual(status, 200)
        self.assertIn("Usuário e senha redefinidos", page)
        self.assertIn("value='gleicilene'", page)
        self.assertIn("value='NovaSenha2026'", page)
        # O aviso fica embaixo do formulário do cartão.
        self.assertLess(page.index("Salvar nova senha"),
                        page.index("Usuário e senha redefinidos"))

    def test_tela_de_login_tambem_tem_olhinho(self):
        _, server = self._start()
        status, _, body = self._request(server, "GET", "/")
        page = body.decode()
        self.assertEqual(status, 401)
        self.assertIn("data-eye='login-senha'", page)
        self.assertIn("input.type = show ? 'text' : 'password'", page)

    def test_troca_senha_mantem_navegador_atual_e_derruba_sessao_antiga(self):
        service, server = self._start()
        status, headers, _ = self._login(server)
        self.assertEqual(status, 303)
        old_cookie = _pair(_cookies(headers)[0])
        status, headers, _ = self._change(
            server, old_cookie, user="gleicilene",
            new_password="NovaSenha2026")
        self.assertEqual(status, 303)
        cookies = _cookies(headers)
        self.assertEqual(len(cookies), 1)
        self.assertIn("ponte_login=", cookies[0])
        new_cookie = _pair(cookies[0])
        self.assertNotEqual(new_cookie, old_cookie)
        self.assertEqual(service.panel_login_credentials(),
                         ("gleicilene", "NovaSenha2026"))

        # Navegador atual continua logado com o cookie novo.
        status, _, body = self._request(
            server, "GET", "/", headers={"Cookie": new_cookie})
        self.assertEqual(status, 200)
        # Sessão antiga (outro navegador) deixa de valer.
        status, _, body = self._request(
            server, "GET", "/", headers={"Cookie": old_cookie})
        self.assertEqual(status, 401)
        self.assertIn("name='usuario'", body.decode())
        status, _, _ = self._request(
            server, "GET", "/caixinha", headers={"Cookie": old_cookie})
        self.assertEqual(status, 401)

    def test_login_apos_troca_usa_nova_senha_e_recusa_antiga(self):
        _, server = self._start()
        _, headers, _ = self._login(server)
        old_cookie = _pair(_cookies(headers)[0])
        status, _, _ = self._change(
            server, old_cookie, user="gleicilene",
            new_password="NovaSenha2026")
        self.assertEqual(status, 303)
        status, headers, _ = self._login(server)
        self.assertEqual(status, 401)
        self.assertEqual(_cookies(headers), [])
        status, headers, _ = self._login(
            server, user="gleicilene", password="NovaSenha2026")
        self.assertEqual(status, 303)
        cookie = _pair(_cookies(headers)[0])
        status, _, body = self._request(
            server, "GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("Conectado", body.decode())

    def test_nova_senha_vale_como_token_e_token_longo_continua(self):
        _, server = self._start()
        _, headers, _ = self._login(server)
        cookie = _pair(_cookies(headers)[0])
        status, _, _ = self._change(
            server, cookie, user="gleicilene",
            new_password="NovaSenha2026")
        self.assertEqual(status, 303)

        status, headers, _ = self._request(
            server, "GET", "/?token=NovaSenha2026")
        self.assertEqual(status, 303)
        self.assertEqual(dict(headers).get("Location"), "/")
        token_cookies = [_pair(c) for c in _cookies(headers)]
        self.assertTrue(any(c.startswith("ponte_status=")
                            for c in token_cookies))
        status, _, body = self._request(
            server, "GET", "/",
            headers={"Cookie": "; ".join(token_cookies)})
        self.assertEqual(status, 200)
        self.assertIn("Conectado", body.decode())

        status, headers, _ = self._request(
            server, "GET", "/caixinha?token=NovaSenha2026")
        self.assertEqual(status, 303)
        self.assertEqual(dict(headers).get("Location"), "/caixinha")

        # A senha antiga não abre mais o painel pelo link.
        status, _, _ = self._request(server, "GET", "/?token=adminadmin")
        self.assertEqual(status, 401)

        # Token longo interno continua valendo (link e Bearer).
        status, headers, _ = self._request(
            server, "GET", f"/?token={TOKEN}")
        self.assertEqual(status, 303)
        status, _, _ = self._request(
            server, "GET", "/login",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        status, _, _ = self._request(
            server, "GET", "/login",
            headers={"Authorization": "Bearer NovaSenha2026"})
        self.assertEqual(status, 200)
        status, _, _ = self._request(
            server, "GET", "/login",
            headers={"Authorization": "Bearer errado"})
        self.assertEqual(status, 401)

    def test_validacoes_nao_alteram_credenciais(self):
        service, server = self._start()
        _, headers, _ = self._login(server)
        cookie = _pair(_cookies(headers)[0])
        cases = [
            ({"user": "gleicilene", "new_password": "NovaSenha2026",
              "confirm": "OutraSenha2026"}, "não são iguais"),
            ({"user": "", "new_password": "NovaSenha2026"}, "usuário"),
            ({"user": "ad min", "new_password": "NovaSenha2026"}, "espaços"),
            ({"user": "gleicilene", "new_password": ""}, "nova senha"),
            ({"user": "x" * 65, "new_password": "NovaSenha2026"},
             "no máximo 64"),
            ({"user": "gleicilene", "new_password": "x" * 201},
             "no máximo 200"),
        ]
        for kwargs, expected in cases:
            status, headers, _ = self._change(server, cookie, **kwargs)
            self.assertEqual(status, 303, kwargs)
            location = unquote_plus(dict(headers).get("Location"))
            self.assertIn("erro=", location, kwargs)
            self.assertIn(expected, location, kwargs)
            self.assertEqual(_cookies(headers), [], kwargs)
        self.assertEqual(service.panel_login_credentials(),
                         ("admin", "adminadmin"))
        # A senha padrão continua valendo e a sessão atual segue ativa.
        status, _, _ = self._request(
            server, "GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        status, headers, _ = self._login(server)
        self.assertEqual(status, 303)
        self.assertTrue(_cookies(headers))

        # Sem login, a troca é recusada.
        status, headers, _ = self._change(
            server, None, user="gleicilene", new_password="NovaSenha2026")
        self.assertEqual(status, 401)
        self.assertEqual(_cookies(headers), [])

    def test_persistencia_apos_recriar_servico(self):
        data_dir = tempfile.mkdtemp()
        _, server = self._start(data_dir=data_dir)
        _, headers, _ = self._login(server)
        cookie = _pair(_cookies(headers)[0])
        status, _, _ = self._change(
            server, cookie, user="gleicilene",
            new_password="Persistente2026")
        self.assertEqual(status, 303)

        service2, server2 = self._start(data_dir=data_dir)
        self.assertEqual(service2.panel_login_credentials(),
                         ("gleicilene", "Persistente2026"))
        status, _, _ = self._login(server2)
        self.assertEqual(status, 401)
        status, headers, _ = self._login(
            server2, user="gleicilene", password="Persistente2026")
        self.assertEqual(status, 303)
        cookie2 = _pair(_cookies(headers)[0])
        status, _, _ = self._request(
            server2, "GET", "/", headers={"Cookie": cookie2})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
