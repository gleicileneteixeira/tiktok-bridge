"""Login do painel usuário/senha (2026-12-28, pedido da Gleice).

Sem procurar token: abre o painel, cai em /entrar, padrão
admin/adminadmin na stack e no local, trocável na stack/.env
(BRIDGE_PANEL_USER/BRIDGE_PANEL_PASSWORD) e no bonequinho de
usuário no topo do painel — não em Configurações, e Fluxo/Automação
é aba separada (vale na hora, hash no banquinho, cookies antigos
derrubados). Token não entra mais por URL. Sem rede, sem segredo real.
"""
import http.client
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import panel_auth  # noqa: E402
from app.caixinha import (_user_menu_html, auth_cookie_headers,  # noqa: E402
                          auth_cookie_ok, render_documentation_page)
from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))


class TestCredenciais(unittest.TestCase):
    def test_padrao_admin_adminadmin(self):
        self.assertTrue(panel_auth.check_credentials(
            "admin", "adminadmin", {}))
        self.assertTrue(panel_auth.check_credentials(
            " Admin ", "adminadmin", {}))
        self.assertFalse(panel_auth.check_credentials(
            "admin", "errada", {}))
        self.assertFalse(panel_auth.check_credentials(
            "outra", "adminadmin", {}))

    def test_trocavel_na_stack_env(self):
        values = {"BRIDGE_PANEL_USER": "gleice",
                  "BRIDGE_PANEL_PASSWORD": "senha-forte-123"}
        self.assertTrue(panel_auth.check_credentials(
            "gleice", "senha-forte-123", values))
        self.assertFalse(panel_auth.check_credentials(
            "admin", "adminadmin", values))

    def test_senha_fraca_configurada_nao_entra_e_explica(self):
        for weak in ("admin", "curta", "senha123"):
            values = {"BRIDGE_PANEL_PASSWORD": weak}
            self.assertIsNotNone(panel_auth.password_config_error(values))
            self.assertFalse(panel_auth.check_credentials(
                "admin", weak, values))

    def test_senha_guardada_hash_e_validacao_nova(self):
        stored = panel_auth.hash_password("nova-senha-boa")
        self.assertNotIn("nova-senha-boa", stored)
        self.assertTrue(panel_auth.check_credentials(
            "admin", "nova-senha-boa", {}, stored_hash=stored))
        self.assertFalse(panel_auth.check_credentials(
            "admin", "adminadmin", {}, stored_hash=stored))
        self.assertIsNotNone(panel_auth.validate_new_password(
            "admin", "adminadmin"))
        self.assertIsNotNone(panel_auth.validate_new_password(
            "admin", "curta"))
        self.assertIsNone(panel_auth.validate_new_password(
            "admin", "nova-senha-boa"))

    def test_cookie_validade_assinatura_e_troca_de_senha(self):
        secret = panel_auth.cookie_secret("token-maquina", {})
        cookie = auth_cookie_headers(secret, "localhost", "")[0]
        pair = cookie.split(";", 1)[0]
        self.assertTrue(auth_cookie_ok(pair, secret))
        self.assertFalse(auth_cookie_ok(
            pair, secret, now=time.time() + 9 * 3600))
        self.assertFalse(auth_cookie_ok(pair[:-2] + "00", secret))
        novo = panel_auth.cookie_secret(
            "token-maquina", {},
            stored_hash=panel_auth.hash_password("outra-senha-boa"))
        self.assertFalse(auth_cookie_ok(pair, novo))

    def test_safe_next_sem_open_redirect_nem_token(self):
        self.assertEqual(panel_auth.safe_next("/caixinha?aba=dms"),
                         "/caixinha?aba=dms")
        self.assertEqual(panel_auth.safe_next("https://evil.example/"), "/")
        self.assertEqual(panel_auth.safe_next("//evil.example/"), "/")
        self.assertEqual(panel_auth.safe_next("/?token=segredo"), "/")

    def test_login_so_esqueceu_sua_senha_sem_stack_env(self):
        page = panel_auth.render_login_page("/")
        self.assertIn("Esqueceu sua senha?", page)
        self.assertNotIn("stack", page.lower())
        self.assertNotIn(".env", page)
        self.assertNotIn("BRIDGE_PANEL_PASSWORD", page)
        erro = panel_auth.password_config_error(
            {"BRIDGE_PANEL_PASSWORD": "curta"})
        self.assertNotIn("stack", erro.lower())
        self.assertNotIn(".env", erro)
        self.assertNotIn("BRIDGE_PANEL_PASSWORD", erro)

    def test_trava_tentativas(self):
        limiter = panel_auth.LoginRateLimiter()
        for i in range(5):
            limiter.record_failure("1.2.3.4", now=1000 + i)
        self.assertGreater(limiter.retry_after("1.2.3.4", now=1010), 0)
        self.assertEqual(limiter.retry_after("5.6.7.8", now=1010), 0)
        limiter.record_success("1.2.3.4")
        self.assertEqual(limiter.retry_after("1.2.3.4", now=1010), 0)

    def test_composes_stack_e_local_com_padrao_trocavel(self):
        for name in ("docker-compose.yml", "docker-compose.vps.yml",
                     "docker-compose.local.yml",
                     "instalador/windows/docker-compose.yml",
                     "instalador/docker-compose.maquina.yml",
                     "instalador/docker-compose.servidor.yml"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("${BRIDGE_PANEL_USER:-admin}", text, name)
            self.assertIn("${BRIDGE_PANEL_PASSWORD:-adminadmin}",
                          text, name)


class TestLoginHttp(unittest.TestCase):
    def setUp(self):
        panel_auth.LIMITER._failures.clear()
        panel_auth.LIMITER._locked_until.clear()
        config = Config({
            "TIKSOCKET_TOKEN": "token-teste",
            "CHATWOOT_URL": "http://127.0.0.1:9",
            "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
            "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
            "BRIDGE_STATUS_TOKEN": "token-maquina-teste",
            "BRIDGE_HOST": "127.0.0.1", "BRIDGE_PORT": "0",
            "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        })
        tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
        tiktok.login_state.return_value = {
            "state": "open", "profile": {"username": "gleicy.cnh"}}
        self.service = BridgeService(
            config, Store(config.sqlite_path), tiktok, chatwoot)
        self.service.guard.mark_authenticated_read(process="teste")
        self.server = BridgeHTTPServer(config, self.service).build_server()
        threading.Thread(
            target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.service.stop()

    def _req(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, response.getheaders(), data)
        conn.close()
        return result

    def _login(self, user="admin", password="adminadmin", next_path="/"):
        body = urllib.parse.urlencode(
            {"usuario": user, "senha": password, "next": next_path})
        return self._req(
            "POST", "/entrar",
            {"Content-Type": "application/x-www-form-urlencoded"},
            body.encode())

    @staticmethod
    def _cookie(headers):
        cookies = [v for k, v in headers if k.lower() == "set-cookie"]
        return cookies[0].split(";", 1)[0] if cookies else ""

    def test_sem_login_tela_entrar_e_padrao_funciona(self):
        status, headers, _ = self._req("GET", "/caixinha?aba=dms")
        self.assertEqual(status, 303)
        self.assertIn("/entrar", dict(headers)["Location"])
        status, _, body = self._req("GET", "/entrar?next=/caixinha")
        self.assertEqual(status, 200)
        self.assertIn("Usuário", body.decode())
        self.assertIn("Senha", body.decode())
        status, headers, _ = self._login(next_path="/caixinha")
        self.assertEqual(status, 303)
        cookie = self._cookie(headers)
        status, _, _ = self._req(
            "GET", "/caixinha", {"Cookie": cookie})
        self.assertEqual(status, 200)

    def test_senha_errada_visivel_e_token_url_nao_entra(self):
        status, _, body = self._login(password="errada")
        self.assertEqual(status, 401)
        self.assertIn("não conferem", body.decode())
        status, headers, _ = self._req(
            "GET", "/?token=token-maquina-teste")
        self.assertEqual(status, 303)
        self.assertIn("/entrar", dict(headers)["Location"])
        self.assertNotIn("token-maquina-teste",
                         dict(headers)["Location"])

    def test_bonequinho_topo_e_fluxo_separado(self):
        _, headers, _ = self._login()
        cookie = self._cookie(headers)
        for path in ("/", "/caixinha?aba=dms", "/caixinha?aba=fluxo",
                     "/caixinha?aba=configuracoes",
                     "/caixinha?aba=comentarios",
                     "/caixinha/documentacao"):
            status, _, body = self._req(
                "GET", path, {"Cookie": cookie})
            self.assertEqual(status, 200, path)
            page = body.decode()
            self.assertIn("class='user-menu'", page, path)
            self.assertIn(
                "aria-label='Usuário do painel: GitHub, versão atual, "
                "atualizar, documentação, trocar senha ou sair'",
                page, path)
            # Git, versão/atualização e documentação dentro do
            # bonequinho; nada dos três espalhado fora dele.
            before_menu, menu = page.split("class='user-menu'", 1)
            self.assertNotIn("github.com/gleicileneteixeira/tiktok-bridge",
                             before_menu, path)
            self.assertNotIn("href='/caixinha/documentacao'",
                             before_menu, path)
            self.assertNotIn("⬆ Atualizar versão", before_menu, path)
            self.assertIn("github.com/gleicileneteixeira/tiktok-bridge",
                          menu, path)
            self.assertIn("href='/caixinha/documentacao'", menu, path)
            self.assertIn("Versão atual:", menu, path)
            self.assertLess(menu.index("Versão atual:"),
                            menu.index("⬆ Atualizar versão"), path)
            self.assertEqual(page.count("action='/atualizar'"), 1, path)
            self.assertIn("Trocar senha do painel", page, path)
            self.assertIn("Sair do painel", page, path)
            # Senha só no bonequinho: um formulário por página.
            self.assertEqual(page.count("name='nova_senha'"), 1, path)
            self.assertIn("3 · Fluxo/Automação", page, path)
            self.assertIn("4 · Configurações", page, path)
        # Configurações: contas, sem fluxo/automação nem cartão senha.
        _, _, body = self._req(
            "GET", "/caixinha?aba=configuracoes", {"Cookie": cookie})
        page = body.decode()
        self.assertIn("Contas do TikTok (multi-contas)", page)
        self.assertNotIn("name='auto_message_text'", page)
        self.assertNotIn("Acesso ao painel (usuário e senha)", page)
        # Fluxo/Automação separado: automação, sem contas.
        _, _, body = self._req(
            "GET", "/caixinha?aba=fluxo", {"Cookie": cookie})
        page = body.decode()
        self.assertIn("name='auto_message_text'", page)
        self.assertNotIn("Contas do TikTok (multi-contas)", page)
        # Caixinha avulsa: menu só sai, sem formulário quebrado.
        avulsa = _user_menu_html("/", allow_change=False)
        self.assertIn("Sair do painel", avulsa)
        self.assertNotIn("nova_senha", avulsa)
        self.assertIn("bonequinho", render_documentation_page())

    def test_trocar_senha_bonequinho_vale_na_hora_e_volta(self):
        _, headers, _ = self._login()
        cookie = self._cookie(headers)
        form = urllib.parse.urlencode({
            "voltar": "/caixinha?aba=fluxo",
            "novo_usuario": "admin", "senha_atual": "adminadmin",
            "nova_senha": "minha-senha-nova",
            "confirmar_senha": "minha-senha-nova"})
        status, headers, _ = self._req(
            "POST", "/caixinha/senha-painel",
            {"Cookie": cookie,
             "Content-Type": "application/x-www-form-urlencoded"},
            form.encode())
        self.assertEqual(status, 303)
        location = dict(headers)["Location"]
        self.assertIn("aba=fluxo", location)
        self.assertIn("aviso=", location)
        # Hash guardado, nunca a senha em texto.
        stored = self.service.store.get_state("panel_password_hash")
        self.assertTrue(stored.startswith("pbkdf2$"))
        self.assertNotIn("minha-senha-nova", stored)
        # Cookie antigo derrubado; padrão não entra mais; nova entra.
        status, headers, _ = self._req("GET", "/", {"Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertIn("/entrar", dict(headers)["Location"])
        self.assertEqual(self._login()[0], 401)
        status, headers, _ = self._login(password="minha-senha-nova")
        self.assertEqual(status, 303)
        novo_cookie = self._cookie(headers)
        # Sair limpa o cookie.
        status, headers, _ = self._req(
            "POST", "/sair", {"Cookie": novo_cookie}, b"")
        self.assertEqual(status, 303)
        self.assertIn("Max-Age=0", self._cookie(headers) +
                      ";".join(v for k, v in headers
                               if k.lower() == "set-cookie"))

    def test_troca_recusada_nao_mexe(self):
        _, headers, _ = self._login()
        cookie = self._cookie(headers)
        for form_data in (
                {"senha_atual": "errada", "nova_senha": "minha-senha-nova",
                 "confirmar_senha": "minha-senha-nova"},
                {"senha_atual": "adminadmin",
                 "nova_senha": "minha-senha-nova",
                 "confirmar_senha": "outra-senha-boa"},
                {"senha_atual": "adminadmin", "nova_senha": "curta",
                 "confirmar_senha": "curta"}):
            form = urllib.parse.urlencode(form_data)
            status, headers, _ = self._req(
                "POST", "/caixinha/senha-painel",
                {"Cookie": cookie,
                 "Content-Type": "application/x-www-form-urlencoded"},
                form.encode())
            self.assertEqual(status, 303)
            self.assertIn("erro=", dict(headers)["Location"])
        self.assertFalse(
            self.service.store.get_state("panel_password_hash"))
        self.assertEqual(self._login()[0], 303)


if __name__ == "__main__":
    unittest.main()
