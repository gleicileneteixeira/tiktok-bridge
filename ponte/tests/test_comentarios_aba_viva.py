"""Aba Comentários sempre viva, filtros, backlog e período.

Sem rede: automática desligada mostra chegando sem responder;
backlog recente sem resposta nossa fica aguardando; antigo demais
é antigo ignorado; já respondido nunca repete; ao ligar ela escolhe
o período (sem padrão na primeira vez).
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


def _service(data_dir=None):
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_STATUS_TOKEN": "segredo",
        "BRIDGE_HOST": "127.0.0.1",
        "BRIDGE_PORT": "0",
        "BRIDGE_DATA_DIR": data_dir or tempfile.mkdtemp(),
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.login_state.return_value = {
        "state": "open", "profile": {"username": "gleicy.cnh"}}
    tiktok.me.return_value = {"profile": {"username": "gleicy.cnh"}}
    tiktok.reply_comment.return_value = {"id": "resposta-1"}
    tiktok.start_chat.return_value = {"id": "msg-1", "chat_id": "c1"}
    tiktok.like_comment.return_value = {"ok": True}
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    service._my_username = "gleicy.cnh"
    return service, tiktok, config


def _settings(service, enabled=False, period=None):
    return service.update_caixinha_settings(
        True, False, "", comment_auto_enabled=enabled,
        comment_auto_period_days=period,
        comment_auto_keywords="kit, quero",
        comment_auto_text="Oi, {usuario}! Me chama no WhatsApp.")


class TestAbaVivaBacklogPeriodo(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok, self.config = _service()
        self.addCleanup(self.service.stop)
        _settings(self.service, enabled=False)

    def test_desligada_lista_filtros_backlog_e_ordem_abas(self):
        now = time.time()
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "author_nickname": "Maria",
             "text": "quero o kit", "at": now - 2 * DAY},
            "p1", "https://example.invalid/v/1", caption="Vídeo do kit")
        self.service.handle_comment(
            {"id": "c2", "author": "joana", "text": "lindo!",
             "at": now - DAY}, "p1", None, caption="Vídeo do kit")
        self.service.handle_comment(
            {"id": "c3", "author": "ana", "text": "quero",
             "at": now - 40 * DAY}, "p1", None)
        self.tiktok.reply_comment.assert_not_called()
        data = self.service.comment_panel_data("todos")
        self.assertEqual(data["counts"]["todos"], 3)
        self.assertEqual(data["counts"]["aguardando"], 1)
        self.assertEqual(data["counts"]["antigos"], 1)
        self.assertEqual(data["counts"]["sem_gatilho"], 1)
        self.assertEqual(
            self.service.store.get_comment_inbox("c1")["state"],
            "aguardando")
        self.assertEqual(
            self.service.store.get_comment_inbox("c3")["state"], "antigo")
        # Aba mostra mesmo desligada, abrindo em Todos.
        self.tiktok.user_posts.return_value = []
        page = cx.render_caixinha_page(
            {"aba": ["comentarios"]}, self.service,
            cx.LocalUI(self.tiktok))
        for text in ("Automação desligada — só mostrando, sem responder",
                     "Maria (@maria)", "quero o kit",
                     "1 comentário(s) aguardando resposta",
                     "Responder aguardando agora",
                     "Deixar só daqui para frente",
                     "Todos (3)", "Aguardando resposta (1)",
                     "Antigos ignorados (1)"):
            self.assertIn(text, page)
        # Ordem: Principal · DMs · Comentários · Fluxo · Configurações.
        labels = ["1 · Principal", "2 · DMs", "3 · Comentários",
                  "4 · Fluxo/Automação", "5 · Configurações"]
        positions = [page.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        # Conta escolhida preservada nas abas/filtros.
        tabs = cx._tabs_html("comentarios", conta=7)
        self.assertIn("aba=comentarios&conta=7", tabs)
        inbox = cx._comment_inbox_html(data, conta=7)
        self.assertIn("conta=7", inbox)

    def test_periodo_sem_padrao_e_lembra_escolha(self):
        self.assertIsNone(
            self.service.caixinha_settings()["comment_auto_period_days"])
        with self.assertRaises(ValueError) as ctx:
            _settings(self.service, enabled=True, period=None)
        self.assertIn("escolha de qual tempo", str(ctx.exception))
        _settings(self.service, enabled=True, period=30)
        self.assertEqual(
            self.service.caixinha_settings()["comment_auto_period_days"],
            30)
        # Desligar e religar sem passar período lembra a última escolha.
        _settings(self.service, enabled=False, period=None)
        _settings(self.service, enabled=True, period=None)
        self.assertEqual(
            self.service.caixinha_settings()["comment_auto_period_days"],
            30)
        # Tela: nenhum radio marcado na primeira vez.
        service2, tiktok2, _ = _service()
        self.addCleanup(service2.stop)
        page = cx.render_caixinha_page(
            {"aba": ["fluxo"]}, service2, cx.LocalUI(tiktok2))
        self.assertIn("name='comment_auto_period_days'", page)
        self.assertNotIn(
            "name='comment_auto_period_days' value='30' checked", page)
        self.assertIn("sem marcar, a automática não liga", page)

    def test_periodo_30_responde_backlog_fora_nao(self):
        now = time.time()
        dentro = {"id": "c1", "author": "maria", "text": "quero o kit",
                  "at": now - 10 * DAY}
        fora = {"id": "c2", "author": "joana", "text": "quero o kit",
                "at": now - 40 * DAY}
        self.service.handle_comment(dentro, "p1", None)
        self.service.handle_comment(fora, "p1", None)
        self.tiktok.reply_comment.assert_not_called()
        _settings(self.service, enabled=True, period=30)
        # Varredura seguinte pega dentro do período, fora não.
        self.service.handle_comment(dentro, "p1", None)
        self.service.handle_comment(fora, "p1", None)
        self.tiktok.reply_comment.assert_called_once()
        self.assertEqual(
            self.service.store.get_comment_inbox("c1")["state"],
            "respondido")
        self.assertEqual(
            self.service.store.get_comment_inbox("c2")["state"], "antigo")

    def test_periodo_7_fora_do_periodo_nao_responde_nem_aguarda(self):
        now = time.time()
        comment = {"id": "c1", "author": "maria", "text": "quero",
                   "at": now - 10 * DAY}
        self.service.handle_comment(comment, "p1", None)
        _settings(self.service, enabled=True, period=7)
        self.service.handle_comment(comment, "p1", None)
        self.tiktok.reply_comment.assert_not_called()
        data = self.service.comment_panel_data("aguardando")
        self.assertEqual(data["counts"]["aguardando"], 0)
        self.assertEqual(data["records"], [])
        # Mas continua visível em Todos, não some.
        self.assertEqual(
            self.service.comment_panel_data("todos")["counts"]["todos"], 1)

    def test_so_daqui_pra_frente_backlog_botao_e_deixar(self):
        now = time.time()
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "text": "quero",
             "at": now - DAY}, "p1", None)
        _settings(self.service, enabled=True, period=0)
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "text": "quero",
             "at": now - DAY}, "p1", None)
        # Backlog não responde sozinho no só-daqui-para-frente.
        self.tiktok.reply_comment.assert_not_called()
        # Botão dela também respeita o período: 0 aguardando nele.
        result = self.service.respond_comment_backlog(limit=10)
        self.assertEqual(result["sent"], 0)
        # Deixar só daqui para frente limpa o aguardando registrado.
        self.assertEqual(self.service.dismiss_comment_backlog(), 1)
        self.assertEqual(
            self.service.store.get_comment_inbox("c1")["state"],
            "ignorado")

    def test_botao_backlog_responde_rodada_sem_repetir(self):
        now = time.time()
        for i in range(3):
            self.service.handle_comment(
                {"id": f"c{i}", "author": f"pessoa{i}",
                 "text": "quero o kit", "at": now - DAY},
                "p1", None)
        _settings(self.service, enabled=False, period=30)
        result = self.service.respond_comment_backlog(limit=2)
        self.assertEqual(result["sent"], 2)
        self.assertEqual(result["total"], 3)
        result = self.service.respond_comment_backlog(limit=10)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(self.tiktok.reply_comment.call_count, 3)
        # De novo: já respondido nunca repete.
        result = self.service.respond_comment_backlog(limit=10)
        self.assertEqual(result["sent"], 0)
        self.assertEqual(self.tiktok.reply_comment.call_count, 3)

    def test_ja_respondido_na_thread_sai_do_aguardando(self):
        now = time.time()
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "text": "quero",
             "at": now - DAY,
             "replies": [{"author": "gleicy.cnh",
                          "text": "Oi! Me chama no WhatsApp."}]},
            "p1", None)
        record = self.service.store.get_comment_inbox("c1")
        self.assertEqual(record["state"], "respondido")
        self.assertEqual(
            self.service.comment_panel_data("aguardando")
            ["counts"]["aguardando"], 0)
        _settings(self.service, enabled=True, period=30)
        self.service.handle_comment(
            {"id": "c1", "author": "maria", "text": "quero",
             "at": now - DAY}, "p1", None)
        self.tiktok.reply_comment.assert_not_called()

    def test_manual_marca_respondido_e_nao_repete_apos_reinicio(self):
        now = time.time()
        comment = {"id": "c1", "author": "maria", "text": "quero",
                   "at": now - DAY}
        self.service.handle_comment(comment, "p1", None)
        self.service.reply_comment_manual(
            "p1", "c1", "Oi, Maria! Me chama no WhatsApp.",
            author="maria", comment_text="quero")
        self.assertEqual(
            self.service.store.get_comment_inbox("c1")["state"],
            "respondido")
        with self.assertRaises(ValueError):
            self.service.reply_comment_manual(
                "p1", "c1", "de novo", author="maria")
        # Reinício com o mesmo banquinho: automática não repete.
        service2, tiktok2, _ = _service(self.config.data_dir)
        self.addCleanup(service2.stop)
        _settings(service2, enabled=True, period=30)
        service2.handle_comment(comment, "p1", None)
        tiktok2.reply_comment.assert_not_called()
        self.assertEqual(self.tiktok.reply_comment.call_count, 1)

    def test_rodada_limite_10_resto_aguardando(self):
        now = time.time()
        comments = [
            {"id": f"c{i}", "author": f"pessoa{i}", "text": "quero",
             "at": now - DAY} for i in range(12)]
        for comment in comments:
            self.service.handle_comment(comment, "p1", None)
        _settings(self.service, enabled=True, period=30)
        self.service.record_comments_data({"posts": [{
            "id": "p1", "url": "", "caption": "Vídeo",
            "comments": comments}]})
        self.assertEqual(self.tiktok.reply_comment.call_count, 10)
        self.assertEqual(
            self.service.comment_panel_data("aguardando")
            ["counts"]["aguardando"], 2)


if __name__ == "__main__":
    unittest.main()
