"""Fiação da trava no BridgeService/render (mock, sem rede).

SIMULADO: sessão caída é simulada com exceção logged_out e mocks;
não prova login real nem DM real.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.server import render_status_page  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


def _service():
    config = Config({"BRIDGE_LIGHT_MODE":"false","ACCEPT_MESSAGE_REQUESTS":"true","SEEN_WATCH_ENABLED":"true",
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "COMMENT_POLL_SECONDS": "300",
        "COMMENTS_ENABLED": "true",
    })
    store = Store(config.sqlite_path)
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    return BridgeService(config, store, tiktok, chatwoot), tiktok, chatwoot


class LoggedOut(Exception):
    code = "logged_out"


class TestWiring(unittest.TestCase):
    def test_open_sem_leitura_nao_mostra_conectado(self):
        service, tiktok, _ = _service()
        service.handle_event("connection.update", {"connection": "open"})
        self.assertEqual(service.status_text(), "Desconhecido")
        page = render_status_page(service, {"state": "open"}, "")
        self.assertIn("Desconhecido", page)
        self.assertNotIn("Conectado —", page)

    def test_resync_ok_marca_conectado(self):
        service, tiktok, _ = _service()
        tiktok.chats.return_value = []
        service.resync()
        self.assertEqual(service.status_text(), "Conectado")

    def test_logged_out_para_consultas_envio_e_avisa_uma_vez(self):
        service, tiktok, chatwoot = _service()
        tiktok.chats.side_effect = LoggedOut("logged_out: Login expired")
        service.resync()
        service.resync()  # segunda vez: zero consulta nova
        self.assertEqual(tiktok.chats.call_count, 1)
        self.assertEqual(service.status_text(), "Desconectado")
        service.poll_comments()
        tiktok.notifications.assert_not_called()
        service.handle_outbound({
            "event": "message_created", "message_type": "outgoing",
            "private": False, "content": "oi", "id": 1,
            "conversation": {"id": 9, "custom_attributes": {
                "tiktok_tipo": "dm", "tiktok_chat_id": "c1"}},
        })
        tiktok.send_message.assert_not_called()
        # aviso único ao Chatwoot (ensure_conversation chamado 1 vez)
        self.assertEqual(chatwoot.ensure_conversation.call_count, 1)
        page = render_status_page(service, {"state": "open"}, "")
        self.assertIn("Desconectado", page)

    def test_retomada_manual_nao_marca_conectado(self):
        service, tiktok, _ = _service()
        service.guard.on_logged_out(process="teste")
        tiktok.request_qr.return_value = {}
        service.request_new_qr()
        self.assertTrue(service.guard.allow_query())
        self.assertEqual(service.status_text(), "Desconhecido")
        events = [e["event"] for e in service.guard.events]
        self.assertIn("retomada_manual", events)
        self.assertIn("volume", events)

    def test_chats_update_do_listener_prova_sessao(self):
        service, _tiktok, _ = _service()
        self.assertEqual(service.status_text(), "Desconhecido")
        service.handle_event("chats.update", [])
        self.assertEqual(service.status_text(), "Conectado")
        service.guard.on_logged_out(process="teste")
        service.handle_event("chats.update", [])
        self.assertEqual(service.status_text(), "Desconectado")


if __name__ == "__main__":
    unittest.main()


class TestReinicioSessaoBoa(unittest.TestCase):
    def test_reinicio_volta_sozinho_apos_leitura_autenticada(self):
        # Processo novo (reinício): guard nasce sem parada e sem leitura.
        service, tiktok, _ = _service()
        self.assertTrue(service.guard.allow_query())
        self.assertEqual(service.status_text(), "Desconhecido")
        # Primeira leitura autenticada ok (resync/chats): volta sozinho,
        # sem retomada manual.
        tiktok.chats.return_value = []
        service.resync()
        self.assertEqual(service.status_text(), "Conectado")
