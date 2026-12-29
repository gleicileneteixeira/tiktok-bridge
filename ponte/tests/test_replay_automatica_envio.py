"""Replay de DM antiga, automática repetida e envio long-read/404."""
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
from app.tiksocket_client import TikSocketError  # noqa: E402


def _service(**overrides):
    values = {
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
    }
    values.update(overrides)
    config = Config(values)
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    chatwoot.ensure_conversation.return_value = 7
    chatwoot.create_message.return_value = {"id": 99}
    tiktok.send_message.return_value = {"id": "s1"}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    service._send_retry_delay = 0
    return service, tiktok, chatwoot


CHAT = {"id": "0:1:111:222", "name": "Maria", "unread": 1}


class TestReplayDm(unittest.TestCase):
    def test_resync_replay_id_instavel_nao_duplica(self):
        service, _, chatwoot = _service()
        msg = {"id": "m1", "kind": "text", "text": "Oi", "from_me": False}
        self.assertTrue(service.handle_dm_message(CHAT, msg, source="resync"))
        # Replay com id diferente (leitura nova) e mesmo texto: não duplica.
        replay = {"id": "m999", "kind": "text", "text": "Oi", "from_me": False}
        self.assertFalse(service.handle_dm_message(CHAT, replay, source="resync"))
        self.assertEqual(chatwoot.create_message.call_count, 1)
        # Ao vivo, "oi" de novo com id novo é mensagem legítima: entrega.
        live = {"id": "m1000", "kind": "text", "text": "Oi", "from_me": False}
        self.assertTrue(service.handle_dm_message(CHAT, live, source="live"))
        self.assertEqual(chatwoot.create_message.call_count, 2)
        service.stop()

    def test_concorrente_mesma_dm_uma_vez(self):
        service, _, chatwoot = _service()
        msg = {"id": "m1", "kind": "text", "text": "Oi", "from_me": False}
        threads = [threading.Thread(
            target=service.handle_dm_message, args=(CHAT, dict(msg)))
            for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(chatwoot.create_message.call_count, 1)
        service.stop()

    def test_falha_chatwoot_libera_para_tentar_de_novo(self):
        service, _, chatwoot = _service()
        chatwoot.create_message.side_effect = [
            Exception("chatwoot fora"), {"id": 5}]
        msg = {"id": "m1", "kind": "text", "text": "Oi", "from_me": False}
        self.assertFalse(service.handle_dm_message(CHAT, msg))
        self.assertTrue(service.handle_dm_message(CHAT, msg))
        service.stop()

    def test_resync_coalescido_e_replay_nao_agenda_automatica(self):
        service, tiktok, chatwoot = _service(
            AUTO_MESSAGE_DELAY_SECONDS="0.05",
            AUTO_MESSAGE_MIN_INTERVAL_SECONDS="0")
        service.update_caixinha_settings(True, True, "Chama no WhatsApp")
        time.sleep(0.15)  # varredura ao ligar termina
        tiktok.send_message.reset_mock()
        chatwoot.create_message.reset_mock()
        tiktok.chats.reset_mock()
        service.store.set_state(
            "auto_message_last_episode:0:1:111:222", "")
        service.store.set_state("auto_message_last_at:0:1:111:222", "0")
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [
            {"id": "m1", "kind": "text", "text": "Oi", "from_me": False,
             "at": time.time() - 60}]
        service._last_backlog_scan_at = 0
        service.resync(force=True)
        service.resync()  # rajada: coalescido, zero leitura nova
        service.resync()
        self.assertEqual(tiktok.chats.call_count, 1)
        self.assertEqual(chatwoot.create_message.call_count, 1)
        time.sleep(0.15)
        # Automática do episódio disparou uma vez só.
        self.assertEqual(tiktok.send_message.call_count, 1)
        # Replay do mesmo episódio não agenda/dispara de novo.
        service._last_backlog_scan_at = 0
        service.resync(force=True)
        time.sleep(0.15)
        self.assertEqual(tiktok.send_message.call_count, 1)
        self.assertEqual(chatwoot.create_message.call_count, 1)
        service.stop()


class TestAutomaticaTelaManda(unittest.TestCase):
    def test_env_false_nao_trava_tela(self):
        service, tiktok, _ = _service(
            AUTO_MESSAGE_ENABLED="false",
            AUTO_MESSAGE_DELAY_SECONDS="0.05",
            AUTO_MESSAGE_MIN_INTERVAL_SECONDS="0")
        tiktok.chats.return_value = []
        tiktok.messages.return_value = []
        # Antes da primeira escolha na tela, false nasce desligada.
        self.assertFalse(service.caixinha_settings()["auto_message_enabled"])
        # Ligar na tela salva e vale, mesmo com false no .env/stack.
        settings = service.update_caixinha_settings(
            True, True, "Chama no WhatsApp")
        self.assertTrue(settings["auto_message_enabled"])
        self.assertTrue(service.caixinha_settings()["auto_message_enabled"])
        self.assertTrue(service._schedule_auto_message("0:1:111:222"))
        time.sleep(0.15)
        tiktok.send_message.assert_called_once()
        service.stop()

    def test_estado_salvo_vence_env(self):
        service, _, _ = _service(AUTO_MESSAGE_ENABLED="false")
        service.store.set_state("auto_message_enabled", "1")
        service.store.set_state("auto_message_text", "Chama no WhatsApp")
        self.assertTrue(service.caixinha_settings()["auto_message_enabled"])
        service.stop()
        service, _, _ = _service(AUTO_MESSAGE_ENABLED="true")
        service.store.set_state("auto_message_enabled", "0")
        self.assertFalse(service.caixinha_settings()["auto_message_enabled"])
        service.stop()

    def test_sem_env_tela_manda(self):
        service, _, _ = _service()
        settings = service.update_caixinha_settings(
            True, True, "Chama no WhatsApp")
        self.assertTrue(settings["auto_message_enabled"])
        service.stop()

class TestEnvioLongRead404(unittest.TestCase):
    def _payload(self, chat_id="0:1:111:222"):
        return {
            "event": "message_created", "message_type": "outgoing",
            "private": False, "id": 42, "content": "Oi",
            "conversation": {"id": 7, "custom_attributes": {
                "tiktok_tipo": "dm", "tiktok_chat_id": chat_id}},
        }

    def test_queue_timeout_espera_e_repete_mesmo_client_id(self):
        service, tiktok, _ = _service()
        tiktok.send_message.side_effect = [
            TikSocketError(502, "unavailable",
                           "send queue timeout: a long read held the page; "
                           "nothing was typed, safe to retry"),
            TikSocketError(502, "unavailable",
                           "send queue timeout: a long read held the page; "
                           "nothing was typed, safe to retry"),
            {"id": "s1"},
        ]
        service.handle_outbound(self._payload())
        self.assertEqual(tiktok.send_message.call_count, 3)
        ids = [c.kwargs["client_id"] for c in tiktok.send_message.call_args_list]
        self.assertEqual(ids, ["chatwoot-42"] * 3)
        self.assertEqual(service.counters["enviada"], 1)
        self.assertEqual(service.counters["erro"], 0)
        service.stop()

    def test_404_resolve_chat_atual_e_envia(self):
        service, tiktok, _ = _service()
        tiktok.chats.return_value = [
            {"id": "0:1:111:222", "name": "Maria"},
            {"id": "0:1:999:222", "name": "Maria"},
        ]
        # Id guardado na conversa é o atual; o do webhook está velho.
        service.store.save_conversation("0:1:999:222", "tiktok-chat-x", 7)
        tiktok.send_message.side_effect = [
            TikSocketError(404, "not_found", "chat 0:1:111:222 not found"),
            {"id": "s1"},
        ]
        service.handle_outbound(self._payload())
        self.assertEqual(tiktok.send_message.call_count, 2)
        self.assertEqual(tiktok.send_message.call_args_list[1][0][0],
                         "0:1:999:222")
        self.assertEqual(service.counters["enviada"], 1)
        service.stop()

    def test_404_sem_resolucao_certa_falha_visivel_sem_chutar(self):
        service, tiktok, chatwoot = _service()
        service.store.save_display_map(7, "tiktok-chat-x")
        tiktok.chats.return_value = [
            {"id": "0:1:111:333", "name": "Outra"},
            {"id": "0:1:111:444", "name": "Outra2"},
        ]
        tiktok.send_message.side_effect = TikSocketError(
            404, "not_found", "chat not found")
        service.handle_outbound(self._payload())
        self.assertEqual(tiktok.send_message.call_count, 1)
        self.assertEqual(service.counters["erro"], 1)
        chatwoot.create_message.assert_called_once()
        service.stop()

    def test_varredura_para_quando_envio_comeca(self):
        service, tiktok, _ = _service(
            AUTO_MESSAGE_DELAY_SECONDS="5",
            AUTO_MESSAGE_MIN_INTERVAL_SECONDS="0")
        service.update_caixinha_settings(True, True, "Chama no WhatsApp")
        service._sends_active = 1
        chats = [{"id": "a"}, {"id": "b"}]
        self.assertEqual(service.scan_auto_message_backlog(chats), 0)
        tiktok.messages.assert_not_called()
        service._sends_active = 0
        service.stop()


if __name__ == "__main__":
    unittest.main()
