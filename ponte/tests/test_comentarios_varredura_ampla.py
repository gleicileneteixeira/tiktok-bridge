"""Varredura ampla de comentários (print 2026-12-29 01:59).

Automação ligada últimos 30 dias, "lendo em segundo plano" e
filtros todos (0), mesmo com muitos comentários não respondidos.
Causas: leitura presa aos 3/5 vídeos mais recentes, notificações
só no poll, progresso invisível e campo de data real do TikSocket
("created") ignorado. Sem rede.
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
    tiktok.login_state.return_value = {
        "state": "open", "profile": {"username": "gleicy.cnh"}}
    tiktok.me.return_value = {"profile": {"username": "gleicy.cnh"}}
    tiktok.reply_comment.return_value = {"id": "resposta-1"}
    tiktok.like_comment.return_value = {"ok": True}
    tiktok.notifications.return_value = []
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    service._my_username = "gleicy.cnh"
    service._comment_retry_pause_seconds = 0
    service._comment_batch_pause_seconds = 0
    return service, tiktok


class TestVarreduraAmpla(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok = _service()
        self.addCleanup(self.service.stop)

    def test_muitos_videos_comentario_antigo_dentro_30_dias(self):
        now = time.time()
        self.service.set_comment_automation(True, "30")
        self.service.wait_comment_refresh(5)
        # 40 vídeos: os 3 mais recentes sem comentário útil, o
        # comentário esperando está no vídeo 35 (dentro de 30 dias)
        # e outro fora do período no vídeo 39.
        posts = []
        for i in range(40):
            posts.append({
                "id": f"p{i}", "caption": f"Vídeo {i}",
                "created": int(now - i * DAY // 2),
                "comments": 1,
            })
        self.tiktok.user_posts.return_value = posts

        def post_comments(post_id, limit=50):
            if post_id == "p35":
                return [{"id": "c35", "author": "maria",
                         "author_nickname": "Maria",
                         "text": "quero o kit",
                         "created": int(now - 10 * DAY)}]
            if post_id == "p39":
                return [{"id": "c39", "author": "joana",
                         "text": "quero",
                         "created": int(now - 45 * DAY)}]
            return []

        self.tiktok.post_comments.side_effect = post_comments
        status = self.service.refresh_comments_now(limit_posts=3)
        # Não ficou preso a 3 vídeos: listou amplo e conferiu todos.
        self.tiktok.user_posts.assert_called_with(
            "gleicy.cnh", limit=100)
        self.assertEqual(status["videos_total"], 40)
        self.assertEqual(status["videos_done"], 40)
        self.assertEqual(status["comments_found"], 2)
        self.assertEqual(status["error"], "")
        data = self.service.comment_panel_data("todos")
        by_id = {r["comment_id"]: r for r in data["records"]}
        # Dentro de 30 dias: aparece (e automática ligada respondeu
        # ou ficou aguardando, nunca some). Data real "created".
        self.assertIn("c35", by_id)
        self.assertAlmostEqual(
            by_id["c35"]["comment_at"], now - 10 * DAY, delta=2)
        self.assertIn(by_id["c35"]["state"],
                      ("aguardando", "respondido"))
        # Fora do período: antigo ignorado, não aguardando.
        self.assertEqual(by_id["c39"]["state"], "antigo")
        aguardando = self.service.comment_panel_data("aguardando")
        self.assertNotIn(
            "c39", [r["comment_id"] for r in aguardando["records"]])

    def test_notificacao_descobre_comentario_em_video_antigo(self):
        now = time.time()
        self.tiktok.user_posts.return_value = [
            {"id": "novo1", "caption": "Novo", "comments": 0}]
        self.tiktok.notifications.return_value = [
            {"id": "n1", "kind": "comment", "post_id": "velho9",
             "users": ["ana"], "text": "quero", "created": int(now)}]
        self.tiktok.post_comments.side_effect = lambda pid, limit=50: (
            [{"id": "c9", "author": "ana", "text": "quero o kit",
              "created": int(now - DAY)}] if pid == "velho9" else [])
        status = self.service.refresh_comments_now(limit_posts=3)
        self.tiktok.notifications.assert_called_with(
            kind="comment", count=50)
        self.assertEqual(status["notifications_found"], 1)
        data = self.service.comment_panel_data("todos")
        self.assertEqual(data["counts"]["aguardando"], 1)
        self.assertEqual(data["records"][0]["comment_id"], "c9")

    def test_progresso_e_erro_visiveis_na_aba(self):
        now = time.time()
        self.tiktok.user_posts.return_value = [
            {"id": "p1", "caption": "Vídeo bom", "comments": 1},
            {"id": "p2", "caption": "Vídeo lento", "comments": 1},
        ]

        def post_comments(post_id, limit=50):
            if post_id == "p2":
                raise TimeoutError("timed out")
            return [{"id": "c1", "author": "maria", "text": "quero",
                     "created": int(now - DAY)}]

        self.tiktok.post_comments.side_effect = post_comments
        status = self.service.refresh_comments_now(limit_posts=3)
        self.assertEqual(status["videos_done"], 1)
        self.assertEqual(status["videos_failed"], 1)
        self.assertTrue(status["video_errors"])
        self.assertIn("demorou demais", status["video_errors"][0])
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        self.service.wait_comment_refresh(5)
        for text in ("Última leitura:", "1 de 2 vídeo(s) conferidos",
                     "1 comentário(s) achados",
                     "aguardando resposta", "Vídeo lento",
                     "demorou demais", "Atualizar comentários agora",
                     "até 100 vídeos recentes"):
            self.assertIn(text, page)
        self.assertNotIn("timed out", page)
        self.assertNotIn("Carregar 5 vídeos", page)

    def test_atualizar_forca_e_nao_zera(self):
        now = time.time()
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "text": "quero",
             "created": int(now - DAY)}, "p1", None)
        self.assertEqual(
            self.service.comment_panel_data()["counts"]["todos"], 1)
        # Nova tentativa agendada para daqui a pouco: sem force não
        # lê; com force (botão) lê na hora, sem zerar o registrado.
        self.service._comment_read_next_retry_at = time.time() + 300
        self.service._comment_read_last_ok_at = time.time()
        self.tiktok.user_posts.return_value = []
        self.service.request_comment_refresh(force=False)
        self.tiktok.user_posts.assert_not_called()
        self.service.request_comment_refresh(force=True)
        self.service.wait_comment_refresh(5)
        self.tiktok.user_posts.assert_called()
        data = self.service.comment_panel_data("todos")
        self.assertEqual(data["counts"]["todos"], 1)
        self.assertEqual(data["records"][0]["comment_id"], "c1")
        # Zero devolvido pelo TikTok é resultado visível, não silêncio.
        self.assertIn("não devolveu nenhum vídeo",
                      data["read_status"]["error"])
        # Progresso sobrevive a atualizar a página/reiniciar serviço
        # com o mesmo banquinho.
        other = BridgeService(
            self.service.config, self.service.store,
            self.tiktok, mock.MagicMock())
        self.addCleanup(other.stop)
        self.assertIsNotNone(
            other.comment_read_status()["finished_at"])

    def test_zero_comentarios_mostra_resultado(self):
        self.tiktok.user_posts.return_value = [
            {"id": f"p{i}", "caption": f"V{i}", "comments": 0}
            for i in range(12)]
        status = self.service.refresh_comments_now(limit_posts=3)
        self.assertEqual(status["error"], "")
        self.assertEqual(status["comments_found"], 0)
        self.assertEqual(
            status["progress"]["videos_skipped_no_comments"], 12)
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        self.service.wait_comment_refresh(5)
        self.assertIn("Última leitura:", page)
        self.assertIn("0 comentário(s) achados", page)


if __name__ == "__main__":
    unittest.main()
