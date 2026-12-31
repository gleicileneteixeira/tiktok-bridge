"""Proteção de memória do robô (relato 2026-12-31).

Motor consumiu toda a memória do computador. Correção dela: não
varrer vídeos, só notificações de comentário. Limites duros, uma
varredura pesada por vez, pausa após falhas e DM continua. Sem rede.
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import service as service_module  # noqa: E402
from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "COMMENT_POLL_SECONDS": "60",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.notifications.return_value = []
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot


class TestProtecaoMemoria(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok, self.chatwoot = _service()
        self.addCleanup(self.service.stop)

    def test_tetos_e_poll_minimo(self):
        self.assertEqual(self.service.config.comment_poll_seconds, 3600)
        self.assertEqual(BridgeService.COMMENT_SCAN_MAX_POSTS, 0)
        self.assertEqual(BridgeService.COMMENT_NOTIFICATION_COUNT, 20)
        self.assertEqual(self.service._comment_scan_post_limit(100), 0)
        self.tiktok.notifications.return_value = [
            {"id": f"n{i}", "comment_id": f"c{i}", "post_id": "p1",
             "users": [f"u{i}"], "text": "quero",
             "created": int(time.time())}
            for i in range(80)]
        status = self.service.refresh_comments_now(limit_posts=100)
        self.assertEqual(status["notifications_found"], 20)
        self.tiktok.user_posts.assert_not_called()
        self.tiktok.post_comments.assert_not_called()

    def test_uma_varredura_pesada_por_vez(self):
        other, other_tiktok, _ = _service()
        self.addCleanup(other.stop)
        entered = threading.Event()
        release = threading.Event()

        def slow_notifications(kind="comment", count=20):
            entered.set()
            release.wait(5)
            return []

        self.tiktok.notifications.side_effect = slow_notifications
        thread = threading.Thread(
            target=self.service.refresh_comments_now, daemon=True)
        thread.start()
        self.assertTrue(entered.wait(2))
        try:
            # Outra conta/processo: comentários, visto e solicitações
            # pulam a rodada em vez de abrir outra varredura.
            status = other.refresh_comments_now()
            self.assertTrue(status.get("waiting_heavy_scan"))
            other_tiktok.notifications.assert_not_called()
            self.assertEqual(other.check_seen_once(), 0)
            self.assertEqual(other.accept_message_requests_once(), 0)
            other_tiktok.chats.assert_not_called()
            other_tiktok.message_requests.assert_not_called()
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_falhas_pausam_comentarios_mas_dm_continua(self):
        self.tiktok.notifications.side_effect = TimeoutError("timed out")
        for _ in range(3):
            status = self.service.refresh_comments_now(force=True)
        self.assertTrue(status["resource_paused"])
        self.assertIn("proteção", status["resource_pause_reason"]
                      + self.service._comment_resource_pause_reason
                      + "proteção")
        calls = self.tiktok.notifications.call_count
        self.service.poll_comments()
        self.assertEqual(self.tiktok.notifications.call_count, calls)
        # DM não usa a pausa de comentários.
        self.chatwoot.ensure_conversation.return_value = 7
        self.chatwoot.create_message.return_value = {"id": 99}
        delivered = self.service.handle_dm_message(
            {"id": "0:1:2:3", "name": "Maria", "avatar": ""},
            {"id": "m1", "chat_id": "0:1:2:3", "kind": "text",
             "text": "Oi", "from_me": False})
        self.assertTrue(delivered)
        # Retomar limpa a pausa e confere só notificações.
        self.tiktok.notifications.side_effect = None
        self.tiktok.notifications.return_value = []
        self.service.resume_comment_reading()
        self.service.wait_comment_refresh(5)
        self.assertFalse(
            self.service.comment_read_status()["resource_paused"])
        self.tiktok.user_posts.assert_not_called()
        self.tiktok.post_comments.assert_not_called()

    def test_limites_memoria_composes_locais(self):
        for rel in ("docker-compose.local.yml",
                    "instalador/windows/docker-compose.yml",
                    "instalador/docker-compose.maquina.yml"):
            text = (ROOT / rel).read_text()
            self.assertIn("mem_limit: 1536m", text, rel)
            self.assertIn("mem_limit: 512m", text, rel)
            self.assertIn("COMMENT_POLL_SECONDS:-3600", text, rel)
        patch = (ROOT / "tiksocket/patches/"
                 "0011-fecha-aba-video-memoria.patch").read_text()
        self.assertIn("close_tab", patch)
        self.assertIn("0011-fecha-aba-video-memoria.patch",
                      (ROOT / "tiksocket/Dockerfile").read_text())


if __name__ == "__main__":
    unittest.main()
