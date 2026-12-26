"""Multi-contas ativas no mesmo robô/painel (2026-12-26).

Sem rede, sem push. Regras provadas:
- adicionar conta com caixa+secret dela sobe serviço separado
  (sessão/caixa/banquinho próprios), conta atual intacta;
- sem caixa+secret não ativa; só um dos dois é erro visível;
- reinício (load_existing) religa as ativas com o secret guardado;
- painel tem seletor de conta e formulário completo;
- webhook vai para a conta cuja caixa assinou, nunca pelo cookie.
"""
import hashlib
import hmac
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import accounts as accounts_mod  # noqa: E402
from app.accounts import AccountManager  # noqa: E402
from app.caixinha import render_caixinha_page  # noqa: E402
from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


def _default_service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "CAIXA-ATUAL",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-atual",
        "BRIDGE_STATUS_TOKEN": "segredo",
        "BRIDGE_HOST": "127.0.0.1",
        "BRIDGE_PORT": "0",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "AUTO_MESSAGE_MIN_INTERVAL_SECONDS": "0",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.login_state.return_value = {
        "state": "open", "profile": {"username": "gleicy.cnh"}}
    tiktok.chats.return_value = []
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return config, service


def _manager(config, service):
    """Gerenciador com TikSocket/Chatwoot falsos (sem rede)."""
    created = {}

    def fake_tiktok(url, token, account):
        client = mock.MagicMock()
        client.account = account
        client.login_state.return_value = {"state": "closed"}
        client.chats.return_value = []
        created.setdefault("tiktok", {})[account] = client
        return client

    def fake_chatwoot(url, identifier):
        client = mock.MagicMock()
        client.identifier = identifier
        created.setdefault("chatwoot", {})[identifier] = client
        return client

    patchers = [
        mock.patch.object(accounts_mod, "TikSocketClient", fake_tiktok),
        mock.patch.object(accounts_mod, "ChatwootClient", fake_chatwoot),
    ]
    for patcher in patchers:
        patcher.start()
    manager = AccountManager(config, service, start_threads=False)
    return manager, created, patchers


class TestAdicionarContaAtiva(unittest.TestCase):
    def setUp(self):
        self.config, self.service = _default_service()
        self.manager, self.created, self.patchers = _manager(
            self.config, self.service)

    def tearDown(self):
        for patcher in self.patchers:
            patcher.stop()
        for svc in self.manager.services():
            svc.stop()

    def test_conta_ativa_separada_atual_intacta(self):
        account = self.manager.add_account(
            "Loja 2", "@loja.dois",
            inbox_identifier="CAIXA-LOJA2",
            webhook_secret="segredo-loja2")
        self.assertEqual(account["status"], "active")
        self.assertEqual(account["session_name"], "loja-dois")
        nova = self.manager.get(account["id"])
        self.assertIsNot(nova, self.service)
        # Sessão, caixa e banquinho próprios.
        self.assertEqual(nova.tiktok.account, "loja-dois")
        self.assertEqual(nova.config.tiktok_account, "loja-dois")
        self.assertEqual(nova.effective_inbox_identifier(), "CAIXA-LOJA2")
        self.assertIn("segredo-loja2", nova.effective_webhook_secrets())
        self.assertIn(os.path.join("contas", "loja-dois"),
                      nova.config.data_dir)
        # IDs de uma conta não vazam para a outra.
        nova.store.mark_history_baseline("dm", ["msg-1"])
        self.assertTrue(nova.store.was_delivered("dm", "msg-1"))
        self.assertFalse(self.service.store.was_delivered("dm", "msg-1"))
        # Atual intacta: mesma caixa, mesmo secret, mesmo serviço.
        self.assertEqual(self.service.effective_inbox_identifier(),
                         "CAIXA-ATUAL")
        self.assertNotIn("segredo-loja2",
                         self.service.effective_webhook_secrets())
        self.assertIs(self.manager.get(9999), self.service)
        self.assertIs(self.manager.get("lixo"), self.service)

    def test_sem_caixa_ou_secret_nao_ativa(self):
        with self.assertRaises(ValueError):
            self.manager.add_account("Loja", "loja",
                                     inbox_identifier="CAIXA")
        with self.assertRaises(ValueError):
            self.manager.add_account("Loja", "loja",
                                     webhook_secret="segredo")
        self.assertEqual(len(self.manager.services()), 1)

    def test_reinicio_religa_ativas_com_secret_guardado(self):
        account = self.manager.add_account(
            "Loja 2", "loja.dois", inbox_identifier="CAIXA-LOJA2",
            webhook_secret="segredo-loja2")
        # "Reinício": gerenciador novo sobre o mesmo banco/dados.
        manager2, _, patchers2 = _manager(self.config, self.service)
        try:
            started = manager2.load_existing()
            self.assertEqual(len(started), 1)
            nova = manager2.get(account["id"])
            self.assertEqual(nova.effective_inbox_identifier(),
                             "CAIXA-LOJA2")
            self.assertIn("segredo-loja2",
                          nova.effective_webhook_secrets())
            # Load de novo não duplica serviço.
            self.assertEqual(manager2.load_existing(), [nova])
        finally:
            for patcher in patchers2:
                patcher.stop()
            for svc in manager2.services():
                svc.stop()

    def test_limite_3_contas_e_liberar_no_codigo(self):
        # Atual + 2 novas = 3 (ela usa 2); a quarta é barrada.
        self.manager.add_account(
            "Loja 2", "loja.dois", inbox_identifier="C2",
            webhook_secret="s2")
        self.manager.add_account(
            "Loja 3", "loja.tres", inbox_identifier="C3",
            webhook_secret="s3")
        with self.assertRaises(ValueError) as ctx:
            self.manager.add_account(
                "Loja 4", "loja.quatro", inbox_identifier="C4",
                webhook_secret="s4")
        self.assertIn("limite de 3 contas", str(ctx.exception))
        self.assertIn("BRIDGE_MAX_ACCOUNTS", str(ctx.exception))
        # Liberar mais é opção de código (.env), sem mexer no painel.
        self.config.max_accounts = 5
        account = self.manager.add_account(
            "Loja 4", "loja.quatro", inbox_identifier="C4",
            webhook_secret="s4")
        self.assertEqual(account["status"], "active")

    def test_painel_seletor_e_formulario_completo(self):
        account = self.manager.add_account(
            "Loja 2", "loja.dois", inbox_identifier="CAIXA-LOJA2",
            webhook_secret="segredo-loja2")
        nova = self.manager.get(account["id"])
        ui = mock.MagicMock()
        ui.chats.return_value = []
        page = render_caixinha_page(
            {"aba": ["configuracoes"]}, nova, ui)
        self.assertIn("accounts-bar", page)
        self.assertIn(f"conta={account['id']}", page)
        self.assertIn("Loja 2 (@loja.dois)", page)
        self.assertIn("ativa, com sessão e caixa próprias", page)
        self.assertIn("name='account_inbox_identifier'", page)
        self.assertIn("name='account_webhook_secret'", page)
        self.assertIn("Adicionar conta", page)
        # Segredo nunca aparece no painel.
        self.assertNotIn("segredo-loja2", page)


class TestServidorMultiContas(unittest.TestCase):
    def setUp(self):
        self.config, self.service = _default_service()
        self.manager, self.created, self.patchers = _manager(
            self.config, self.service)
        self.account = self.manager.add_account(
            "Loja 2", "loja.dois", inbox_identifier="CAIXA-LOJA2",
            webhook_secret="segredo-loja2")
        self.nova = self.manager.get(self.account["id"])
        self.server = BridgeHTTPServer(
            self.config, self.service,
            account_manager=self.manager).build_server()
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        for patcher in self.patchers:
            patcher.stop()
        for svc in self.manager.services():
            svc.stop()

    def _request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", "replace")
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def test_painel_da_conta_pelo_conta_e_cookie(self):
        status, headers, page = self._request(
            "GET",
            f"/caixinha?aba=configuracoes&conta={self.account['id']}",
            headers={"Authorization": "Bearer segredo"})
        self.assertEqual(status, 200)
        self.assertIn("Loja 2", page)
        self.assertIn(f"ponte_conta={self.account['id']}",
                      headers.get("Set-Cookie", ""))

    def test_webhook_vai_para_caixa_que_assinou(self):
        self.service.handle_outbound = mock.MagicMock()
        self.nova.handle_outbound = mock.MagicMock()
        payload = json.dumps({"event": "message_created"}).encode()
        ts = str(int(time.time()))
        signature = "sha256=" + hmac.new(
            b"segredo-loja2", f"{ts}.".encode() + payload,
            hashlib.sha256).hexdigest()
        status, _, _ = self._request(
            "POST", "/webhook/chatwoot", body=payload, headers={
                "Content-Type": "application/json",
                "X-Chatwoot-Timestamp": ts,
                "X-Chatwoot-Signature": signature,
                # Cookie apontando para a atual NÃO pode desviar.
                "Cookie": f"ponte_conta={self.manager.default_id}",
            })
        self.assertEqual(status, 200)
        deadline = time.time() + 5
        while not self.nova.handle_outbound.called \
                and time.time() < deadline:
            time.sleep(0.05)
        self.nova.handle_outbound.assert_called_once()
        self.service.handle_outbound.assert_not_called()

    def test_webhook_sem_assinatura_de_nenhuma_caixa_recusa(self):
        payload = json.dumps({"event": "message_created"}).encode()
        ts = str(int(time.time()))
        status, _, body = self._request(
            "POST", "/webhook/chatwoot", body=payload, headers={
                "Content-Type": "application/json",
                "X-Chatwoot-Timestamp": ts,
                "X-Chatwoot-Signature": "sha256=" + "0" * 64,
            })
        self.assertEqual(status, 401)
        self.assertIn("invalid_signature", body)

    def test_adicionar_conta_pelo_painel(self):
        form = urllib.parse.urlencode({
            "account_name": "Loja 3",
            "account_username": "@loja.tres",
            "account_inbox_identifier": "CAIXA-LOJA3",
            "account_webhook_secret": "segredo-loja3",
        })
        status, headers, _ = self._request(
            "POST", "/caixinha/contas", body=form, headers={
                "Authorization": "Bearer segredo",
                "Content-Type": "application/x-www-form-urlencoded",
            })
        self.assertEqual(status, 303)
        location = headers.get("Location", "")
        self.assertIn("conta=", location)
        accounts = self.manager.accounts()
        loja3 = [a for a in accounts if a["name"] == "Loja 3"]
        self.assertEqual(len(loja3), 1)
        self.assertEqual(loja3[0]["status"], "active")
        svc = self.manager.get(loja3[0]["id"])
        self.assertEqual(svc.effective_inbox_identifier(), "CAIXA-LOJA3")


if __name__ == "__main__":
    unittest.main()
