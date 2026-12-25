"""Confirmação de entrega: eco da bolha + PATCH no ATTO (2026-12-25).

Fato: DM enviada virava "A ponte não confirmou a entrega" porque a
ponte nunca avisava o ATTO (PATCH delivered/source_id) e descartava o
eco from_me do TikTok.
"""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import TikSocketError  # noqa: E402


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "COMMENT_POLL_SECONDS": "300",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service._echo_confirm_wait = 2.0
    service._send_retry_delay = 0
    service.store.save_display_map(7, "tiktok-chat-0:1:2:3")
    return service, tiktok, chatwoot


def _payload(mid=42):
    return {
        "event": "message_created", "message_type": "outgoing", "private": False,
        "id": mid, "content": "Oi",
        "conversation": {"id": 7, "custom_attributes": {
            "tiktok_tipo": "dm", "tiktok_chat_id": "0:1:2:3"}},
    }


def _echo(service, client_id=None):
    msg = {"id": "eco1", "kind": "text", "text": "Oi", "from_me": True}
    if client_id:
        msg["client_id"] = client_id
    service._confirm_echo({"id": "0:1:2:3"}, msg)


class TestConfirmacaoEntrega(unittest.TestCase):
    def test_sucesso_confirma_delivered_no_atto(self):
        service, tiktok, chatwoot = _service()
        tiktok.send_message.return_value = {"id": "m1", "pending": False}
        service.handle_outbound(_payload())
        chatwoot.update_message_status.assert_called_once_with(
            "tiktok-chat-0:1:2:3", 7, 42, "delivered",
            external_source_id="m1", external_error=None)
        self.assertEqual(service.counters["enviada"], 1)

    def test_bolha_pendente_eco_confirma_sem_duplicar(self):
        service, tiktok, chatwoot = _service()

        def send(*a, **kw):
            threading.Timer(0.05, _echo, args=(service, kw["client_id"])).start()
            return {"id": "", "pending": True}

        tiktok.send_message.side_effect = send
        service.handle_outbound(_payload())
        tiktok.send_message.assert_called_once()
        chatwoot.update_message_status.assert_called_once()
        args, kwargs = chatwoot.update_message_status.call_args
        self.assertEqual(args[3], "delivered")
        self.assertEqual(kwargs["external_source_id"], "eco1")
        events = [e["event"] for e in service.guard.events]
        self.assertIn("envio_confirmado_eco", events)
        entregue = next(e for e in service.guard.events
                        if e["event"] == "envio_entregue")
        self.assertEqual(entregue.get("confirmacao"), "eco_tiktok")

    def test_bolha_pendente_sem_eco_confirma_mesmo_assim(self):
        # Bolha vista na conversa é prova; sem PATCH o ATTO marcava falha.
        service, tiktok, chatwoot = _service()
        service._echo_confirm_wait = 0.05
        tiktok.send_message.return_value = {"id": "", "pending": True}
        service.handle_outbound(_payload())
        chatwoot.update_message_status.assert_called_once()
        self.assertEqual(service.counters["erro"], 0)

    def test_incerto_eco_chega_vira_enviada_sem_retry(self):
        service, tiktok, chatwoot = _service()

        def send(*a, **kw):
            threading.Timer(0.05, _echo, args=(service,)).start()
            raise TikSocketError(0, "timeout", "incerto")

        tiktok.send_message.side_effect = send
        service.handle_outbound(_payload())
        tiktok.send_message.assert_called_once()
        self.assertEqual(service.counters["enviada"], 1)
        self.assertEqual(service.counters["erro"], 0)
        chatwoot.update_message_status.assert_called_once()

    def test_incerto_sem_eco_nao_repete_nem_marca_failed(self):
        service, tiktok, chatwoot = _service()
        service._echo_confirm_wait = 0.05
        tiktok.send_message.side_effect = TikSocketError(0, "timeout", "incerto")
        service.handle_outbound(_payload())
        tiktok.send_message.assert_called_once()
        self.assertEqual(service.counters["erro"], 1)
        # Sem PATCH failed: eco tardio ainda pode confirmar e reviver.
        chatwoot.update_message_status.assert_not_called()
        events = [e["event"] for e in service.guard.events]
        self.assertIn("envio_incerto", events)
        _echo(service)
        chatwoot.update_message_status.assert_called_once()
        self.assertEqual(
            chatwoot.update_message_status.call_args[0][3], "delivered")

    def test_falha_explicita_marca_failed_no_atto(self):
        service, tiktok, chatwoot = _service()
        tiktok.send_message.side_effect = TikSocketError(
            502, "unavailable", "message did not appear in the chat")
        service.handle_outbound(_payload())
        self.assertEqual(tiktok.send_message.call_count, 2)
        args, kwargs = chatwoot.update_message_status.call_args
        self.assertEqual(args[3], "failed")
        self.assertTrue(kwargs["external_error"])


if __name__ == "__main__":
    unittest.main()
