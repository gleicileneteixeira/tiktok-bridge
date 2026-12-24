"""DM-only (decisão da Gleice, 2026-12-24): comentários desligados.

Sem rede: mocks provam que nenhuma varredura de comentários/vídeos/
notificações é chamada por padrão e que DM receber/responder segue
intacta. Religar só com COMMENTS_ENABLED=true.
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
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    return service, tiktok, chatwoot


class TestDmOnly(unittest.TestCase):
    def test_padrao_comentarios_desligados(self):
        service, _, _ = _service()
        self.assertFalse(service.config.comments_enabled)
        self.assertFalse(service.comments_enabled)

    def test_nenhuma_varredura_comentario_video_notificacao(self):
        service, tiktok, _ = _service()
        service._my_username = "gleicy.cnh"
        service.comment_loop()  # retorna na hora, sem fio de varredura
        service.poll_comments()
        service._deliver_post_comments("123", None, set())
        tiktok.notifications.assert_not_called()
        tiktok.user_posts.assert_not_called()
        tiktok.post_comments.assert_not_called()
        tiktok.post.assert_not_called()
        tiktok.me.assert_not_called()

    def test_dm_receber_e_responder_intacta(self):
        service, tiktok, chatwoot = _service()
        chatwoot.ensure_conversation.return_value = 7
        chatwoot.create_message.return_value = {"id": 99}
        service.handle_dm_message(
            {"id": "0:1:2:3", "name": "Maria", "avatar": ""},
            {"id": "m1", "chat_id": "0:1:2:3", "kind": "text",
             "text": "Oi", "from_me": False},
        )
        self.assertEqual(service.counters["dm_recebida"], 1)
        service.handle_outbound({
            "event": "message_created", "message_type": "outgoing",
            "private": False, "id": 42, "content": "Olá!",
            "conversation": {"id": 7, "custom_attributes": {
                "tiktok_tipo": "dm", "tiktok_chat_id": "0:1:2:3"}},
        })
        tiktok.send_message.assert_called_once_with(
            "0:1:2:3", "Olá!", client_id="chatwoot-42")
        self.assertEqual(service.counters["enviada"], 1)
        tiktok.notifications.assert_not_called()
        tiktok.user_posts.assert_not_called()
        tiktok.post_comments.assert_not_called()

    def test_resposta_comentario_desligada_falha_visivel_sem_chamar(self):
        service, tiktok, chatwoot = _service()
        service.store.save_display_map(9, "tiktok-user-maria")
        service.handle_outbound({
            "event": "message_created", "message_type": "outgoing",
            "private": False, "id": 5, "content": "Obrigada!",
            "conversation": {"id": 9, "custom_attributes": {
                "tiktok_tipo": "comentario",
                "tiktok_post_id": "123",
                "tiktok_comment_id": "456"}},
        })
        tiktok.reply_comment.assert_not_called()
        self.assertEqual(service.counters["enviada"], 0)
        self.assertEqual(service.counters["erro"], 1)
        chatwoot.create_message.assert_called_once()
        self.assertIn("só em DM", chatwoot.create_message.call_args[0][2])
        events = [e["event"] for e in service.guard.events]
        self.assertIn("envio_falhou", events)

    def test_religar_so_com_env_true(self):
        service, tiktok, _ = _service(COMMENTS_ENABLED="true")
        self.assertTrue(service.comments_enabled)
        tiktok.notifications.return_value = []
        tiktok.user_posts.return_value = []
        service._my_username = "gleicy.cnh"
        service.poll_comments()
        tiktok.notifications.assert_called_once_with(kind="comment", count=30)
        tiktok.user_posts.assert_called_once_with("gleicy.cnh", limit=5)


if __name__ == "__main__":
    unittest.main()
