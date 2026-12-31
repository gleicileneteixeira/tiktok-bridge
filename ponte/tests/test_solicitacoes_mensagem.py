"""Solicitações de mensagem: aceitar todas, inclusive as paradas.

Pedido da Gleice (2026-12-28): 115 solicitações paradas e a DM não
aparece no ATTO enquanto não aceita. Caminho real do TikSocket
fixado: GET /requests + POST /requests/{chat} (patch 0008 traduz
"Solicitações de mensagem"/"Aceitar").
"""
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import TikSocketClient, TikSocketError  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def _service():
    config = Config({"BRIDGE_LIGHT_MODE":"false","ACCEPT_MESSAGE_REQUESTS":"true","SEEN_WATCH_ENABLED":"true",
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "COMMENT_POLL_SECONDS": "300",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service._requests_pause_seconds = 0
    chatwoot.ensure_conversation.return_value = 7
    chatwoot.create_message.return_value = {"id": 900}
    return service, tiktok, chatwoot


def _req(i, unread=True):
    return {"id": f"0:1:2:{i}", "name": f"Pessoa {i}",
            "preview": "oi", "unread": unread, "avatar": ""}


class TestSolicitacoes(unittest.TestCase):
    def test_padrao_ligado_e_opcao_no_painel(self):
        service, _t, _c = _service()
        self.assertTrue(service.accept_requests_enabled())
        self.assertTrue(service.caixinha_settings()[
            "accept_message_requests"])
        service.update_caixinha_settings(
            True, False, "", accept_message_requests=False)
        self.assertFalse(service.accept_requests_enabled())
        self.assertFalse(service.caixinha_settings()[
            "accept_message_requests"])

    def test_aceita_paradas_em_rodadas_e_entrega_sem_duplicar(self):
        service, tiktok, chatwoot = _service()
        backlog = [_req(i) for i in range(9)]
        tiktok.message_requests.side_effect = [
            backlog[:], backlog[3:], backlog[6:], []]
        tiktok.chats.return_value = []
        tiktok.messages.side_effect = lambda chat_id: [{
            "id": f"m-{chat_id}", "kind": "text", "text": "quero",
            "from_me": False, "at": time.time() - 60}]
        # Proteção de memória: no máximo 3 por rodada.
        self.assertEqual(service.accept_message_requests_once(), 3)
        self.assertEqual(service.accept_message_requests_once(), 3)
        self.assertEqual(service.accept_message_requests_once(), 3)
        self.assertEqual(tiktok.accept_request.call_count, 9)
        # cada DM caiu uma vez no ATTO, com nome da pessoa
        self.assertEqual(chatwoot.create_message.call_count, 9)
        names = [c[0][1] for c in chatwoot.ensure_contact.call_args_list]
        self.assertIn("Pessoa 0", names)
        events = [e["event"] for e in service.guard.events]
        self.assertIn("solicitacao_aceita", events)
        # rodada vazia não aceita nem entrega de novo
        self.assertEqual(service.accept_message_requests_once(), 0)
        self.assertEqual(chatwoot.create_message.call_count, 9)

    def test_ja_entregue_nao_duplica(self):
        service, tiktok, chatwoot = _service()
        service.store.mark_delivered("dm", "m-0:1:2:1", 555)
        tiktok.message_requests.return_value = [_req(1)]
        tiktok.chats.return_value = []
        tiktok.messages.return_value = [{
            "id": "m-0:1:2:1", "kind": "text", "text": "quero",
            "from_me": False, "at": time.time() - 60}]
        self.assertEqual(service.accept_message_requests_once(), 1)
        chatwoot.create_message.assert_not_called()

    def test_desligado_robo_desligado_e_envio_ativo_nao_aceita(self):
        service, tiktok, _c = _service()
        tiktok.message_requests.return_value = [_req(1)]
        service.store.set_state("accept_message_requests", "0")
        self.assertEqual(service.accept_message_requests_once(), 0)
        service.store.set_state("accept_message_requests", "1")
        service.set_robot_enabled(False)
        self.assertEqual(service.accept_message_requests_once(), 0)
        service.set_robot_enabled(True)
        service._sends_active = 1
        self.assertEqual(service.accept_message_requests_once(), 0)
        tiktok.accept_request.assert_not_called()

    def test_falha_visivel_descansa_e_nao_trava_outras(self):
        service, tiktok, _c = _service()
        tiktok.message_requests.return_value = [_req(1), _req(2)]
        tiktok.chats.return_value = []
        tiktok.messages.return_value = []

        def accept(chat_id):
            if chat_id.endswith(":1"):
                raise TikSocketError(502, "unavailable", "botao sumiu")
            return {"ok": True}

        tiktok.accept_request.side_effect = accept
        self.assertEqual(service.accept_message_requests_once(), 1)
        self.assertTrue(any("Não consegui aceitar" in line
                            for line in service.recent_lines))
        # a que falhou descansa: próxima rodada não martela nela
        tiktok.accept_request.reset_mock()
        tiktok.message_requests.return_value = [_req(1)]
        self.assertEqual(service.accept_message_requests_once(), 0)
        tiktok.accept_request.assert_not_called()

    def test_sem_solicitacoes_501_avisa_uma_vez_sem_fingir(self):
        # Regra nova (2026-12-29): 501 no TikSocket real dela não é
        # silêncio — avisa na tela/evento que não está disponível,
        # uma vez, e descansa em vez de martelar.
        service, tiktok, _c = _service()
        tiktok.message_requests.side_effect = TikSocketError(
            501, "not_supported",
            "TikTok web shows no message requests for this account")
        self.assertEqual(service.accept_message_requests_once(), 0)
        self.assertTrue(any("não está disponível" in line
                            for line in service.recent_lines))
        service.accept_message_requests_once()
        self.assertEqual(tiktok.message_requests.call_count, 1)

    def test_cliente_usa_endpoints_reais(self):
        client = TikSocketClient("http://x", "tok", "conta")
        with mock.patch.object(client, "_request",
                               return_value={"requests": [_req(1)]}) as req:
            self.assertEqual(client.message_requests(), [_req(1)])
            req.assert_called_once_with(
                "GET", "/api/accounts/conta/requests")
        with mock.patch.object(client, "_request",
                               return_value={"ok": True}) as req:
            client.accept_request("0:1:2:3")
            args, kwargs = req.call_args
            self.assertEqual(args[:2], ("POST", "/api/accounts/conta/requests/0%3A1%3A2%3A3"))
            self.assertEqual(args[2], {})

    def test_patch_ptbr_e_dockerfile(self):
        patch = pathlib.Path(
            ROOT, "tiksocket", "patches",
            "0008-solicitacoes-mensagem-ptbr.patch").read_text(
                encoding="utf-8")
        self.assertIn("Solicita", patch)
        self.assertIn("Aceitar", patch)
        self.assertIn("wait_idle", patch)
        dockerfile = pathlib.Path(
            ROOT, "tiksocket", "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("0008-solicitacoes-mensagem-ptbr.patch", dockerfile)


if __name__ == "__main__":
    unittest.main()
