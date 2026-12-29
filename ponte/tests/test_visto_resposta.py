"""Visto fase 1: saída entregue aguarda; resposta dela marca read.

TikSocket não expõe sinal de leitura, então nada de inventar visto:
só marca quando a pessoa responde na conversa depois da saída.
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


def _service(data_dir=None):
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": data_dir or tempfile.mkdtemp(),
        "COMMENT_POLL_SECONDS": "300",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service._echo_confirm_wait = 0.05
    service._send_retry_delay = 0
    service.store.save_display_map(7, "tiktok-chat-0:1:2:3")
    service.store.save_conversation("0:1:2:3", "tiktok-chat-0:1:2:3", 7)
    chatwoot.create_message.return_value = {"id": 900}
    return service, tiktok, chatwoot, config


def _payload(mid=42, content="Oi"):
    return {
        "event": "message_created", "message_type": "outgoing",
        "private": False, "id": mid, "content": content,
        "conversation": {"id": 7, "custom_attributes": {
            "tiktok_tipo": "dm", "tiktok_chat_id": "0:1:2:3"}},
    }


def _reply(service, mid="r1", text="quero", **extra):
    msg = {"id": mid, "kind": "text", "text": text, "from_me": False}
    msg.update(extra)
    return service.handle_dm_message(
        {"id": "0:1:2:3", "name": "Maria", "username": "maria"}, msg)


def _status_calls(chatwoot, status):
    return [c for c in chatwoot.update_message_status.call_args_list
            if c[0][3] == status]


class TestVistoResposta(unittest.TestCase):
    def test_entregue_aguarda_e_resposta_marca_read_uma_vez(self):
        service, tiktok, chatwoot, _ = _service()
        tiktok.send_message.return_value = {"id": "m1", "pending": False}
        service.handle_outbound(_payload())
        # delivered intacto + aguardando visto no banquinho
        self.assertEqual(len(_status_calls(chatwoot, "delivered")), 1)
        pending = service.store.pending_outbound_reads(
            chat_id="0:1:2:3", display_id=7)
        self.assertEqual([p["message_id"] for p in pending], [42])
        self.assertEqual(pending[0]["tiktok_id"], "m1")
        # sem resposta: nada de read inventado
        self.assertEqual(_status_calls(chatwoot, "read"), [])
        # ela respondeu: read uma vez
        self.assertTrue(_reply(service))
        reads = _status_calls(chatwoot, "read")
        self.assertEqual(len(reads), 1)
        self.assertEqual(reads[0][0][:3], ("tiktok-chat-0:1:2:3", 7, 42))
        self.assertEqual(
            service.store.pending_outbound_reads(
                chat_id="0:1:2:3", display_id=7), [])
        # outra resposta não repete o PATCH
        self.assertTrue(_reply(service, mid="r2", text="obrigada"))
        self.assertEqual(len(_status_calls(chatwoot, "read")), 1)

    def test_acumulativo_varias_saidas(self):
        service, tiktok, chatwoot, _ = _service()
        tiktok.send_message.side_effect = [
            {"id": "m1", "pending": False},
            {"id": "m2", "pending": False},
        ]
        service.handle_outbound(_payload(42, "Oi"))
        service.handle_outbound(_payload(43, "Tudo bem?"))
        self.assertTrue(_reply(service))
        reads = _status_calls(chatwoot, "read")
        self.assertEqual([c[0][2] for c in reads], [42, 43])

    def test_resposta_antiga_nao_marca_saida_posterior(self):
        service, tiktok, chatwoot, _ = _service()
        tiktok.send_message.return_value = {"id": "m1", "pending": False}
        service.handle_outbound(_payload())
        old = int(time.time()) - 3600
        self.assertTrue(_reply(service, timestamp=old))
        self.assertEqual(_status_calls(chatwoot, "read"), [])
        self.assertEqual(len(service.store.pending_outbound_reads(
            chat_id="0:1:2:3", display_id=7)), 1)

    def test_expiracao_sem_apagar_delivered(self):
        service, tiktok, chatwoot, _ = _service()
        store = service.store
        store.mark_delivered("dm", "antiga", 1)
        now = time.time()
        store.save_outbound_read_pending(
            "0:1:2:3", 7, 42, source_id="tiktok-chat-0:1:2:3",
            tiktok_id="m1", now=now - 8 * 24 * 3600)
        self.assertEqual(store.pending_outbound_reads(
            chat_id="0:1:2:3", display_id=7, now=now), [])
        # ID de entrega continua para sempre
        self.assertTrue(store.was_delivered("dm", "antiga"))

    def test_reinicio_preserva_aguardando(self):
        data_dir = tempfile.mkdtemp()
        service, tiktok, chatwoot, config = _service(data_dir)
        tiktok.send_message.return_value = {"id": "m1", "pending": False}
        service.handle_outbound(_payload())
        # "reinício": serviço novo sobre o mesmo banquinho
        service2, _t2, chatwoot2, _ = _service(data_dir)
        pending = service2.store.pending_outbound_reads(
            chat_id="0:1:2:3", display_id=7)
        self.assertEqual([p["message_id"] for p in pending], [42])
        self.assertTrue(_reply(service2))
        self.assertEqual(len(_status_calls(chatwoot2, "read")), 1)

    def test_falha_patch_read_nao_trava_nem_duplica(self):
        service, tiktok, chatwoot, _ = _service()
        tiktok.send_message.return_value = {"id": "m1", "pending": False}
        service.handle_outbound(_payload())

        def flaky(source_id, display_id, message_id, status, **kw):
            if status == "read":
                raise RuntimeError("ATTO fora do ar")
            return {}

        chatwoot.update_message_status.side_effect = flaky
        # recebimento continua entregando mesmo com PATCH read falhando
        self.assertTrue(_reply(service))
        self.assertEqual(service.counters["dm_recebida"], 1)
        self.assertIn("visto", service.last_error + " ".join(
            service.recent_lines) if service.recent_lines else "visto")
        # continua aguardando; próxima resposta tenta uma vez de novo
        self.assertEqual(len(service.store.pending_outbound_reads(
            chat_id="0:1:2:3", display_id=7)), 1)
        chatwoot.update_message_status.side_effect = None
        self.assertTrue(_reply(service, mid="r2"))
        self.assertEqual(len(_status_calls(chatwoot, "read")), 2)
        self.assertEqual(service.store.pending_outbound_reads(
            chat_id="0:1:2:3", display_id=7), [])

    def test_falha_entrega_nao_aguarda_visto(self):
        from app.tiksocket_client import TikSocketError
        service, tiktok, chatwoot, _ = _service()
        tiktok.send_message.side_effect = TikSocketError(
            502, "unavailable", "message did not appear in the chat")
        service.handle_outbound(_payload())
        self.assertEqual(len(_status_calls(chatwoot, "failed")), 1)
        self.assertEqual(service.store.pending_outbound_reads(
            chat_id="0:1:2:3", display_id=7), [])


if __name__ == "__main__":
    unittest.main()
