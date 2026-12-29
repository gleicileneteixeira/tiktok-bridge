"""Reenvio automático de saída que falhou com erro explícito no TikTok.

Antes, depois de esgotar as tentativas imediatas, a mensagem ficava
como falha no ATTO esperando a pessoa tocar em reenviar. Agora entra
numa fila persistente e é tentada de novo sozinha com o mesmo
client_id (o TikSocket deduplica). Erro incerto (timeout sem
confirmação) fica de fora para não duplicar.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import TikSocketError  # noqa: E402

CHAT_ID = "0:1:111:222"
PAYLOAD = {
    "event": "message_created", "message_type": "outgoing",
    "private": False, "id": 42, "content": "Oi",
    "conversation": {"id": 7, "custom_attributes": {
        "tiktok_tipo": "dm", "tiktok_chat_id": CHAT_ID}},
}


def _service(data_dir=None):
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": data_dir or tempfile.mkdtemp(),
        "AUTO_MESSAGE_ENABLED": "false",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    chatwoot.ensure_conversation.return_value = 7
    chatwoot.create_message.return_value = {"id": 99}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    service.store.save_display_map(7, "tiktok-chat-x")
    service._send_retry_delay = 0
    service._echo_confirm_wait = 0
    service._outbound_retry_first_delay = 0
    return service, tiktok, chatwoot


def _statuses(chatwoot):
    return [c.args[3] for c in chatwoot.update_message_status.call_args_list]


class TestReenvioAutomatico(unittest.TestCase):
    def test_falha_502_agenda_e_reenvia_sozinha_com_mesmo_client_id(self):
        service, tiktok, chatwoot = _service()
        falta = TikSocketError(502, "unavailable", "unavailable")
        tiktok.send_message.side_effect = [falta, falta, {"id": "s1"}]
        service.handle_outbound(PAYLOAD)
        self.assertEqual(tiktok.send_message.call_count, 2)
        self.assertIn("failed", _statuses(chatwoot))
        pendentes = service.store.due_outbound_retries(limit=5)
        self.assertEqual(len(pendentes), 1)
        self.assertEqual(pendentes[0]["message_id"], 42)
        # Reenvio automático: mesma mensagem, mesmo client_id.
        self.assertEqual(service.retry_outbound_once(), 1)
        self.assertEqual(tiktok.send_message.call_count, 3)
        ids = [c.kwargs["client_id"]
               for c in tiktok.send_message.call_args_list]
        self.assertEqual(ids, ["chatwoot-42"] * 3)
        self.assertIn("delivered", _statuses(chatwoot))
        self.assertEqual(service.store.due_outbound_retries(), [])
        service.stop()

    def test_timeout_incerto_nao_agenda_para_nao_duplicar(self):
        service, tiktok, _ = _service()
        tiktok.send_message.side_effect = TikSocketError(
            0, "timeout", "timed out")
        service.handle_outbound(PAYLOAD)
        self.assertEqual(service.store.due_outbound_retries(), [])
        service.stop()

    def test_fila_atravessa_reinicio(self):
        data_dir = tempfile.mkdtemp()
        service, tiktok, _ = _service(data_dir)
        falta = TikSocketError(502, "unavailable", "unavailable")
        tiktok.send_message.side_effect = [falta, falta]
        service.handle_outbound(PAYLOAD)
        self.assertEqual(len(service.store.due_outbound_retries()), 1)
        service.stop()
        # Reinício: outra instância, mesmo banquinho.
        service2, tiktok2, chatwoot2 = _service(data_dir)
        tiktok2.send_message.return_value = {"id": "s2"}
        self.assertEqual(service2.retry_outbound_once(), 1)
        self.assertEqual(tiktok2.send_message.call_count, 1)
        self.assertIn("delivered", _statuses(chatwoot2))
        service2.stop()

    def test_robo_desligado_nao_gasta_tentativa(self):
        service, tiktok, _ = _service()
        tiktok.send_message.side_effect = [
            TikSocketError(502, "unavailable", "unavailable")] * 2
        service.handle_outbound(PAYLOAD)
        service.store.set_state("robot_enabled", "0")
        self.assertEqual(service.retry_outbound_once(), 0)
        self.assertEqual(len(service.store.due_outbound_retries()), 1)
        service.stop()

    def test_desiste_depois_do_limite_e_avisa(self):
        service, tiktok, chatwoot = _service()
        service._outbound_retry_delays = (0.0,)
        falta = TikSocketError(502, "unavailable", "unavailable")
        tiktok.send_message.side_effect = falta
        service.handle_outbound(PAYLOAD)
        self.assertEqual(service.retry_outbound_once(), 1)
        self.assertEqual(service.store.due_outbound_retries(), [])
        avisos = [c.args[2] for c in chatwoot.create_message.call_args_list]
        self.assertTrue(any("tentando de novo automaticamente" in a
                            for a in avisos))
        service.stop()


if __name__ == "__main__":
    unittest.main()
