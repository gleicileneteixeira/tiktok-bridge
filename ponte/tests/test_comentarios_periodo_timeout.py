"""Período na aba Comentários + timeout sem zerar a lista.

Print da Gleice (2026-12-29 00:46): aba atualizada, automação
desligada, erro "timed out" em inglês e filtros todos (0), sem a
pergunta do período ali. Sem rede.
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
from app.tiksocket_client import (  # noqa: E402
    COMMENT_READ_TIMEOUT_SECONDS, TikSocketClient)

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
    return service, tiktok


class TestPeriodoNaAba(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok = _service()
        self.addCleanup(self.service.stop)
        self.tiktok.user_posts.return_value = []

    def test_aba_pergunta_periodo_sem_padrao_e_liga_mesma_verdade(self):
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        self.service.wait_comment_refresh(5)
        for text in ("Ligar respostas automáticas",
                     "De qual tempo pegar os comentários ao ligar?",
                     "Últimas 24 horas", "Últimos 7 dias",
                     "Últimos 30 dias", "Só daqui para frente",
                     "sem marcar, não liga",
                     "action='/caixinha/comentarios-automacao'"):
            self.assertIn(text, page)
        # Nenhum período marcado na primeira vez.
        for value in ("1", "7", "30", "0"):
            self.assertNotIn(
                f"name='comment_auto_period_days' value='{value}' checked",
                page)
        # Sem marcar, não liga.
        with self.assertRaises(ValueError) as ctx:
            self.service.set_comment_automation(True, None)
        self.assertIn("escolha de qual tempo", str(ctx.exception))
        self.assertFalse(
            self.service.caixinha_settings()["comment_auto_enabled"])
        # Ligando pela aba: mesma verdade que o Fluxo lê, exemplos
        # da tela viram efetivos igual salvar no Fluxo.
        self.service.set_comment_automation(True, "30")
        self.service.wait_comment_refresh(5)
        settings = self.service.caixinha_settings()
        self.assertTrue(settings["comment_auto_enabled"])
        self.assertEqual(settings["comment_auto_period_days"], 30)
        self.assertIn("quero", settings["comment_auto_keywords"])
        self.assertTrue(settings["comment_auto_text"])
        fluxo = cx.render_caixinha_page(
            {"aba": ["fluxo"]}, self.service, cx.LocalUI(self.tiktok))
        self.assertIn(
            "name='comment_auto_period_days' value='30' checked", fluxo)
        # Ligada: aba mostra período, trocar e desligar.
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        self.service.wait_comment_refresh(5)
        for text in ("Automação ligada", "últimos 30 dias",
                     "Trocar o período", "Salvar período",
                     "Desligar respostas automáticas",
                     "Editar palavras-chave e respostas em "
                     "Fluxo/Automação"):
            self.assertIn(text, page)
        self.service.set_comment_automation(False)
        self.assertFalse(
            self.service.caixinha_settings()["comment_auto_enabled"])
        # Período lembrado: religar sem marcar usa o último.
        self.service.set_comment_automation(True, None)
        self.service.wait_comment_refresh(5)
        self.assertEqual(
            self.service.caixinha_settings()["comment_auto_period_days"],
            30)


class TestTimeoutSemZerar(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok = _service()
        self.addCleanup(self.service.stop)

    def test_timeout_nao_zera_registrados_e_erro_em_portugues(self):
        now = time.time()
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "text": "quero o kit",
             "at": now - DAY}, "p1", None, caption="Vídeo do kit")
        self.assertEqual(
            self.service.comment_panel_data()["counts"]["todos"], 1)
        # Leitura seguinte estoura o prazo listando os vídeos.
        self.tiktok.user_posts.side_effect = TimeoutError("timed out")
        status = self.service.refresh_comments_now(limit_posts=3)
        self.assertIn("demorou demais", status["error"])
        self.assertNotIn("timed out", status["error"])
        self.assertGreater(status["retry_in_seconds"], 0)
        data = self.service.comment_panel_data("todos")
        self.assertEqual(data["counts"]["todos"], 1)
        self.assertEqual(data["counts"]["aguardando"], 1)
        self.assertEqual(data["records"][0]["comment_id"], "c1")
        # Aba abre na hora com o registrado + erro em português +
        # tentar de novo, sem "timed out" cru.
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        self.service.wait_comment_refresh(5)
        for text in ("quero o kit", "Todos (1)",
                     "Não consegui terminar de ler os comentários",
                     "demorou demais", "Tentar de novo agora",
                     "sem zerar os filtros"):
            self.assertIn(text, page)
        self.assertNotIn("timed out", page)

    def test_leitura_em_rodadas_registra_backlog(self):
        now = time.time()
        self.tiktok.user_posts.return_value = [
            {"id": "p1", "caption": "Vídeo 1"},
            {"id": "p2", "caption": "Vídeo 2"},
            {"id": "p3", "caption": "Vídeo 3"},
        ]
        calls = {"p2": 0}

        def post_comments(post_id, limit=50):
            if post_id == "p2":
                calls["p2"] += 1
                if calls["p2"] == 1:
                    raise TimeoutError("timed out")
                return [{"id": "c2", "author": "joana",
                         "text": "quero", "at": now - 2 * DAY}]
            if post_id == "p1":
                return [{"id": "c1", "author": "maria",
                         "text": "quero o kit", "at": now - DAY}]
            raise TimeoutError("timed out")

        self.tiktok.post_comments.side_effect = post_comments
        status = self.service.refresh_comments_now(limit_posts=3)
        # p1 e p2 (segunda rodada) registrados; p3 falhou nas duas,
        # erro visível e nova tentativa agendada — sem apagar nada.
        data = self.service.comment_panel_data("todos")
        self.assertEqual(data["counts"]["todos"], 2)
        self.assertEqual(data["counts"]["aguardando"], 2)
        self.assertEqual(calls["p2"], 2)
        self.assertIn("demorou demais", status["error"])
        self.assertIn("já foram lidos", status["error"])
        self.assertGreater(status["retry_in_seconds"], 0)
        self.assertIsNotNone(status["last_ok_at"])

    def test_prazo_leitura_comentarios_maior(self):
        self.assertGreaterEqual(COMMENT_READ_TIMEOUT_SECONDS, 60)
        client = TikSocketClient("http://127.0.0.1:9", "t", "conta")
        with mock.patch.object(
                client, "_request", return_value={"comments": []}) as req:
            client.post_comments("p1")
        self.assertEqual(
            req.call_args.kwargs["timeout"],
            COMMENT_READ_TIMEOUT_SECONDS)

    def test_localui_timeout_mantem_ultima_lista_boa(self):
        client = mock.MagicMock()
        client.me.return_value = {"profile": {"username": "gleicy.cnh"}}
        client.user_posts.return_value = [{"id": "p1", "caption": "V"}]
        client.post_comments.return_value = [
            {"id": "c1", "author": "ana", "text": "quero"}]
        ui = cx.LocalUI(client)
        first = ui.comments(limit_posts=3, force=True)
        self.assertEqual(first["posts"][0]["comments"][0]["id"], "c1")
        client.user_posts.side_effect = TimeoutError("timed out")
        second = ui.comments(limit_posts=3, force=True)
        self.assertEqual(second["posts"][0]["comments"][0]["id"], "c1")
        self.assertIn("demorou demais", second["error"])
        self.assertNotIn("timed out", second["error"])


if __name__ == "__main__":
    unittest.main()
