"""Comentários pela página do TikTok Studio, sem varrer vídeos.

Fonte principal tiktokstudio/comment (uma página, até 20, aba
fechada no patch 0012); notificações só de reserva. Sem id real,
aguardando visível e nenhuma resposta fingida. Sem rede.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import TikSocketClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.studio_comments.return_value = []
    tiktok.notifications.return_value = []
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot


def _studio_row(**over):
    row = {
        "id": "123456789", "post_id": "987654321",
        "post_url": "https://www.tiktok.com/@gleicy.cnh/video/987654321",
        "caption": "Aula teórica", "author": "maria",
        "author_nickname": "Maria", "text": "quero o kit",
        "created": int(time.time()), "source": "tiktok_studio",
    }
    row.update(over)
    return row


class TestComentariosTikTokStudio(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok, self.chatwoot = _service()
        self.addCleanup(self.service.stop)

    def test_studio_principal_registra_sem_notificacoes_nem_videos(self):
        self.tiktok.studio_comments.return_value = [_studio_row()]
        status = self.service.refresh_comments_now()
        self.assertEqual(status["studio_found"], 1)
        self.assertEqual(status["comments_from_studio"], 1)
        self.assertEqual(status["comment_source"], "tiktok_studio")
        self.tiktok.studio_comments.assert_called_once_with(limit=20)
        self.tiktok.notifications.assert_not_called()
        self.tiktok.user_posts.assert_not_called()
        self.tiktok.post_comments.assert_not_called()
        record = self.service.store.get_comment_inbox("123456789")
        self.assertEqual(record["state"], "aguardando")
        self.assertEqual(record["caption"], "Aula teórica")
        self.chatwoot.create_message.assert_not_called()
        # Releitura não duplica.
        self.service.refresh_comments_now(force=True)
        self.assertEqual(
            len(self.service.store.comment_inbox_list("todos")), 1)

    def test_teto_20_mesmo_se_studio_devolver_mais(self):
        self.tiktok.studio_comments.return_value = [
            _studio_row(id=str(1000 + i), author=f"u{i}")
            for i in range(80)]
        status = self.service.refresh_comments_now()
        self.assertEqual(status["studio_found"], 20)
        self.assertEqual(
            len(self.service.store.comment_inbox_list("todos")), 20)

    def test_studio_vazio_usa_notificacoes_de_reserva(self):
        self.tiktok.notifications.return_value = [{
            "id": "n1", "comment_id": "555", "post_id": "987654321",
            "users": ["joana"], "text": "quero",
            "created": int(time.time())}]
        status = self.service.refresh_comments_now()
        self.assertEqual(status["comment_source"], "notificacoes_reserva")
        self.assertEqual(status["comments_from_notifications"], 1)
        self.assertIsNotNone(
            self.service.store.get_comment_inbox("555"))

    def test_studio_falha_usa_reserva_e_ambos_falham_pausa(self):
        self.tiktok.studio_comments.side_effect = TimeoutError("timed out")
        self.tiktok.notifications.return_value = [{
            "id": "n1", "comment_id": "555", "post_id": "987654321",
            "users": ["joana"], "text": "quero",
            "created": int(time.time())}]
        status = self.service.refresh_comments_now()
        self.assertEqual(status["comments_from_notifications"], 1)
        self.assertTrue(status["studio_error"])
        self.tiktok.notifications.side_effect = TimeoutError("timed out")
        for _ in range(3):
            status = self.service.refresh_comments_now(force=True)
        self.assertTrue(status["resource_paused"])

    def test_sem_id_real_aguarda_sem_responder(self):
        self.service.store.set_state("comment_auto_enabled", "1")
        self.service.store.set_state("comment_auto_period_days", "30")
        self.service.store.set_state(
            "comment_auto_keywords", "quero, kit")
        self.service.store.set_state(
            "comment_auto_text", "Oi! Me chama no WhatsApp.")
        self.tiktok.studio_comments.return_value = [
            _studio_row(id="", post_id="", post_url="")]
        self.service.refresh_comments_now()
        records = self.service.store.comment_inbox_list("todos")
        self.assertEqual(len(records), 1)
        self.assertTrue(
            records[0]["comment_id"].startswith("studio-sem-id:"))
        self.assertEqual(records[0]["state"], "aguardando")
        self.assertIn("sem o id real", records[0]["reason"])
        self.tiktok.reply_comment.assert_not_called()
        with self.assertRaises(ValueError):
            self.service.reply_comment_manual(
                "987654321", records[0]["comment_id"], "Oi")
        self.tiktok.reply_comment.assert_not_called()

    def test_id_real_depois_substitui_sem_id_sem_duplicar(self):
        self.tiktok.studio_comments.return_value = [_studio_row(id="")]
        self.service.refresh_comments_now()
        self.tiktok.studio_comments.return_value = [_studio_row()]
        self.service.refresh_comments_now(force=True)
        records = self.service.store.comment_inbox_list("todos")
        states = {r["comment_id"]: r["state"] for r in records}
        self.assertEqual(states["123456789"], "aguardando")
        synthetic = [cid for cid in states
                     if cid.startswith("studio-sem-id:")]
        self.assertEqual(len(synthetic), 1)
        self.assertEqual(states[synthetic[0]], "ignorado")

    def test_cliente_e_patch_studio(self):
        client = TikSocketClient("http://127.0.0.1:8787", "t", "default")
        with mock.patch.object(
                client, "_request",
                return_value={"comments": [{"id": "1"}]}) as request:
            self.assertEqual(client.studio_comments(limit=999),
                             [{"id": "1"}])
        path = request.call_args.args[1]
        self.assertIn("/studio/comments?limit=20", path)
        patch = (ROOT / "tiksocket/patches/"
                 "0012-comentarios-tiktok-studio.patch").read_text()
        self.assertIn("https://www.tiktok.com/tiktokstudio/comment",
                      patch)
        self.assertIn("studio_comments_from_dom", patch)
        self.assertIn("studio_comments_from_payloads", patch)
        self.assertIn("await self.web.close_tab()", patch)
        self.assertIn("min(int(limit or 20), 20)", patch)
        self.assertIn(
            "0012-comentarios-tiktok-studio.patch",
            (ROOT / "tiksocket/Dockerfile").read_text())


if __name__ == "__main__":
    unittest.main()
