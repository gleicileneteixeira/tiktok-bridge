"""Fila do envio (2026-12-24): prioridade, prazos, bolha, incerto.

Fato que motivou: envio esperou 52,6 s na fila atras de leituras
longas, a ponte desistiu aos 35 s e o robo executou depois, sem
confirmacao de bolha registrada. Resultado incerto.
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import SEND_TIMEOUT_SECONDS, TikSocketError  # noqa: E402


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
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    return BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot), tiktok, chatwoot


def _payload(mid=42):
    return {
        "event": "message_created", "message_type": "outgoing", "private": False,
        "id": mid, "content": "Oi",
        "conversation": {"id": 7, "custom_attributes": {
            "tiktok_tipo": "dm", "tiktok_chat_id": "0:1:2:3"}},
    }


class TestFilaEnvio(unittest.TestCase):
    def test_varredura_nao_inicia_durante_envio(self):
        service, tiktok, _ = _service()
        order = []
        send_started = threading.Event()
        release_send = threading.Event()

        def slow_send(*args, **kwargs):
            order.append("envio-inicio")
            send_started.set()
            release_send.wait(5)
            order.append("envio-fim")
            return {"id": "m1", "pending": False}

        tiktok.send_message.side_effect = slow_send
        tiktok.notifications.side_effect = lambda **kw: order.append("varredura") or []
        tiktok.user_posts.return_value = []
        service._my_username = "gleicy.cnh"
        sender = threading.Thread(target=service.handle_outbound, args=(_payload(),))
        sender.start()
        self.assertTrue(send_started.wait(5))
        scanner = threading.Thread(target=service.poll_comments)
        scanner.start()
        time.sleep(0.3)
        # Varredura longa nao comecou: envio tem prioridade maxima.
        self.assertNotIn("varredura", order)
        release_send.set()
        sender.join(5)
        scanner.join(5)
        self.assertEqual(order, ["envio-inicio", "envio-fim", "varredura"])
        self.assertEqual(service.counters["enviada"], 1)

    def test_envio_nao_espera_varredura_longa_na_ponte(self):
        service, tiktok, _ = _service()
        scan_started = threading.Event()
        release_scan = threading.Event()

        def long_scan(**kwargs):
            scan_started.set()
            release_scan.wait(5)
            return []

        tiktok.notifications.side_effect = long_scan
        tiktok.user_posts.return_value = []
        service._my_username = "gleicy.cnh"
        scanner = threading.Thread(target=service.poll_comments)
        scanner.start()
        self.assertTrue(scan_started.wait(5))
        started = time.monotonic()
        service.handle_outbound(_payload())
        elapsed = time.monotonic() - started
        release_scan.set()
        scanner.join(5)
        self.assertLess(elapsed, 2.0)
        tiktok.send_message.assert_called_once()
        self.assertEqual(service.counters["enviada"], 1)

    def test_bolha_pendente_conta_como_enviada_sem_retry(self):
        # Igual à caixinha local: bolha apareceu sem erro = enviada. O
        # `pending` do TikSocket (falta do msg-id no DOM em 12 s) não pode
        # virar aviso de erro no Chatwoot nem resultado incerto.
        service, tiktok, chatwoot = _service()
        service.store.save_display_map(7, "tiktok-user-x")
        tiktok.send_message.return_value = {"id": "m1", "pending": True}
        service.handle_outbound(_payload())
        tiktok.send_message.assert_called_once()
        self.assertEqual(service.counters["enviada"], 1)
        self.assertEqual(service.counters["erro"], 0)
        events = [e["event"] for e in service.guard.events]
        self.assertIn("envio_entregue", events)
        self.assertNotIn("envio_incerto", events)
        entregue = next(e for e in service.guard.events if e["event"] == "envio_entregue")
        self.assertEqual(entregue.get("confirmacao"), "bolha_pendente")
        chatwoot.create_message.assert_not_called()

    def test_bolha_ausente_falha_visivel_com_retry_seguro(self):
        service, tiktok, chatwoot = _service()
        service.store.save_display_map(7, "tiktok-user-x")
        tiktok.send_message.side_effect = TikSocketError(
            502, "unavailable", "message did not appear in the chat")
        service.handle_outbound(_payload())
        self.assertEqual(tiktok.send_message.call_count, 2)
        ids = [c.kwargs["client_id"] for c in tiktok.send_message.call_args_list]
        self.assertEqual(ids, ["chatwoot-42", "chatwoot-42"])
        self.assertEqual(service.counters["enviada"], 0)
        self.assertEqual(service.counters["erro"], 1)
        chatwoot.create_message.assert_called_once()

    def test_prazo_ponte_alinhado_com_fila_e_bolha(self):
        # Fila TikSocket <=25 s + abrir/editor/Enter ~20 s + bolha 12 s
        # = 57 s; ponte espera 90 s, nunca corta envio ainda na fila.
        self.assertGreaterEqual(SEND_TIMEOUT_SECONDS, 25 + 20 + 12)
        self.assertEqual(SEND_TIMEOUT_SECONDS, 90)

    def test_patch_0005_prioridade_fila_e_bolha(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        patch = open(os.path.join(
            root, "tiksocket/patches/0005-fila-envio-prioridade.patch")).read()
        dockerfile = open(os.path.join(root, "tiksocket/Dockerfile")).read()
        self.assertIn("class SendPriority", patch)
        self.assertIn("SEND_QUEUE_TIMEOUT = 25.0", patch)
        self.assertIn("stage=queue_acquired", patch)
        self.assertIn("stage=queue_timeout", patch)
        self.assertIn("stage=bubble_confirmed", patch)
        self.assertIn('wait_idle("notificacoes")', patch)
        self.assertIn('wait_idle("comentarios")', patch)
        self.assertIn('wait_idle("videos")', patch)
        self.assertIn("0005-fila-envio-prioridade.patch", dockerfile)


if __name__ == "__main__":
    unittest.main()
