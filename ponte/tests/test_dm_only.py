"""Leitura de comentários sempre viva; automática desligada por padrão.

Sem rede: mocks provam que comentário chegando é registrado/mostrado
mesmo desligado, sem responder sozinho nem mandar para o ATTO, e que
DM segue intacta.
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
    values = {"BRIDGE_LIGHT_MODE":"false","SEEN_WATCH_ENABLED":"true",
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
    def test_padrao_automatica_desligada_leitura_viva(self):
        service, _, _ = _service()
        self.assertFalse(service.config.comments_enabled)
        self.assertTrue(service.comments_enabled)  # leitura sempre viva
        self.assertFalse(service.comment_auto_enabled)

    def test_varredura_registra_sem_responder_desligada(self):
        service, tiktok, chatwoot = _service()
        service.guard.mark_authenticated_read(process="teste")
        service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=False,
            comment_auto_keywords="kit, quero",
            comment_auto_text="Oi! Me chama no WhatsApp.")
        service._my_username = "gleicy.cnh"
        tiktok.notifications.return_value = [
            {"id": "n1", "comment_id": "c1", "post_id": "123",
             "users": ["maria"], "text": "quero o kit"}]
        service.poll_comments()
        tiktok.notifications.assert_called_once_with(
            kind="comment", count=20)
        tiktok.user_posts.assert_not_called()
        tiktok.post_comments.assert_not_called()
        tiktok.reply_comment.assert_not_called()
        record = service.store.get_comment_inbox("c1")
        self.assertEqual(record["state"], "aguardando")
        chatwoot.ensure_contact.assert_not_called()
        chatwoot.create_message.assert_not_called()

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

    def test_resposta_manual_comentario_desligada_envia_e_marca(self):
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
        # Manual não é automática: envia e marca já respondido.
        tiktok.reply_comment.assert_called_once_with("123", "456", "Obrigada!")
        self.assertEqual(service.counters["enviada"], 1)
        self.assertEqual(service.counters["erro"], 0)

    def test_env_true_leitura_viva(self):
        service, tiktok, _ = _service(COMMENTS_ENABLED="true")
        self.assertTrue(service.comments_enabled)
        service.guard.mark_authenticated_read(process="teste")
        tiktok.notifications.return_value = []
        tiktok.user_posts.return_value = []
        service._my_username = "gleicy.cnh"
        service.poll_comments()
        tiktok.notifications.assert_called_once_with(kind="comment", count=20)
        tiktok.user_posts.assert_not_called()
        tiktok.post_comments.assert_not_called()


if __name__ == "__main__":
    unittest.main()
