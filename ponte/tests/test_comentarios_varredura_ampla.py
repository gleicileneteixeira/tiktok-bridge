"""Comentários só pelas notificações, sem varrer vídeos.

Correção da Gleice (2026-12-31): o motor consumiu a memória do
computador. Ela não precisa varrer vídeos; só ficar de olho na
aba/notificações de comentários. Backlog antigo só pelo que a
notificação trouxer. Sem rede.
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import caixinha as cx  # noqa: E402
from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

DAY = 86400


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_STATUS_TOKEN": "segredo",
        "BRIDGE_HOST": "127.0.0.1",
        "BRIDGE_PORT": "0",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.me.return_value = {"profile": {"username": "gleicy.cnh"}}
    tiktok.reply_comment.return_value = {"id": "resposta-1"}
    tiktok.like_comment.return_value = {"ok": True}
    tiktok.notifications.return_value = []
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    service._my_username = "gleicy.cnh"
    return service, tiktok


class TestComentariosSoNotificacoes(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok = _service()
        self.addCleanup(self.service.stop)

    def test_notificacao_registra_sem_abrir_video(self):
        now = time.time()
        self.service.set_comment_automation(True, "30")
        self.service.wait_comment_refresh(5)
        self.tiktok.notifications.return_value = [
            {"id": "n35", "comment_id": "c35", "post_id": "p35",
             "users": ["maria"], "text": "quero o kit",
             "created": int(now - 10 * DAY)},
            {"id": "n39", "comment_id": "c39", "post_id": "p39",
             "users": ["joana"], "text": "quero",
             "created": int(now - 45 * DAY)},
        ]
        status = self.service.refresh_comments_now(limit_posts=100)
        self.tiktok.notifications.assert_called_with(
            kind="comment", count=20)
        self.tiktok.user_posts.assert_not_called()
        self.tiktok.post_comments.assert_not_called()
        self.assertEqual(status["videos_total"], 0)
        self.assertEqual(status["videos_done"], 0)
        self.assertEqual(status["comments_found"], 2)
        self.assertEqual(status["error"], "")
        data = self.service.comment_panel_data("todos")
        by_id = {r["comment_id"]: r for r in data["records"]}
        self.assertIn("c35", by_id)
        self.assertAlmostEqual(
            by_id["c35"]["comment_at"], now - 10 * DAY, delta=2)
        self.assertEqual(by_id["c39"]["state"], "antigo")

    def test_progresso_visivel_sem_promessa_de_videos(self):
        now = time.time()
        self.tiktok.notifications.return_value = [
            {"id": "n1", "comment_id": "c1", "post_id": "p1",
             "users": ["maria"], "text": "quero",
             "created": int(now - DAY)}]
        status = self.service.refresh_comments_now()
        self.assertEqual(status["notifications_found"], 1)
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        self.service.wait_comment_refresh(5)
        for text in ("Última leitura:", "nenhum vídeo varrido",
                     "1 comentário(s) achados",
                     "aguardando resposta",
                     "Atualizar comentários agora",
                     "sem varrer vídeos"):
            self.assertIn(text, page)
        self.assertNotIn("100 vídeos", page)
        self.assertNotIn("Carregar 5 vídeos", page)

    def test_atualizar_forca_e_nao_zera(self):
        now = time.time()
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "text": "quero",
             "created": int(now - DAY)}, "p1", None)
        self.service._comment_read_next_retry_at = time.time() + 300
        self.service._comment_read_last_ok_at = time.time()
        self.tiktok.notifications.reset_mock()
        self.service.request_comment_refresh(force=False)
        self.tiktok.notifications.assert_not_called()
        self.service.request_comment_refresh(force=True)
        self.service.wait_comment_refresh(5)
        self.tiktok.notifications.assert_called_with(
            kind="comment", count=20)
        self.tiktok.user_posts.assert_not_called()
        data = self.service.comment_panel_data("todos")
        self.assertEqual(data["counts"]["todos"], 1)
        other = BridgeService(
            self.service.config, self.service.store,
            self.tiktok, mock.MagicMock())
        self.addCleanup(other.stop)
        self.assertIsNotNone(
            other.comment_read_status()["finished_at"])

    def test_zero_notificacoes_mostra_resultado(self):
        status = self.service.refresh_comments_now()
        self.assertEqual(status["error"], "")
        self.assertEqual(status["comments_found"], 0)
        self.assertEqual(status["videos_total"], 0)
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        self.service.wait_comment_refresh(5)
        self.assertIn("Última leitura:", page)
        self.assertIn("0 comentário(s) achados", page)


if __name__ == "__main__":
    unittest.main()
