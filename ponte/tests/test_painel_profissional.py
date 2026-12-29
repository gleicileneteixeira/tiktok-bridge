"""Painel profissional em TODAS as abas, funções item a item, sem rede."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import caixinha as cx  # noqa: E402
from app.config import Config  # noqa: E402
from app.server import render_status_page  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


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
    tiktok.chats.return_value = [
        {"id": "0:1:2:3", "name": "Maria", "unread": 1}]
    tiktok.messages.return_value = [
        {"id": "m1", "kind": "text", "text": "Oi", "from_me": False}]
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok


class TestPainelProfissional(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok = _service()
        self.addCleanup(self.service.stop)
        self.ui = cx.LocalUI(self.tiktok)

    def _assert_designed(self, page, active_label):
        # Mesmo desenho nas quatro abas: marca, barra de abas e cartões.
        for marker in ("brand-mark", "class='tabs'", ".tab.active",
                       "card-head", "--grad"):
            self.assertIn(marker, page)
        for label in ("1 · Principal", "2 · DMs", "4 · Fluxo/Automação",
                      "5 · Configurações", "3 · Comentários"):
            self.assertIn(label, page)
        self.assertIn(f"tab active' aria-current='page' href=", page)
        self.assertIn(active_label, page)

    def test_principal_profissional_e_funcoes(self):
        self.service.counters.update(
            {"dm_recebida": 2, "enviada": 1, "erro": 0})
        page = render_status_page(
            self.service,
            {"state": "open", "profile": {"username": "gleicy.cnh"}},
            "", lista="recebidas", filtro="nao_respondidas")
        self._assert_designed(page, "1 · Principal")
        for text in ("Conectado — leitura autenticada recente",
                     "Conta: @gleicy.cnh", "Números",
                     "DMs recebidas: 2 — ver",
                     "Respostas enviadas: 1 — ver",
                     "Comentários recebidos:", "Erros: 0",
                     "Última DM:", "Últimos eventos", "Atualizar",
                     'href="/?lista=recebidas&eventos=10"',
                     'href="/?lista=enviadas&eventos=10"',
                     "chip active", "Não respondidas"):
            self.assertIn(text, page)

    def test_dms_profissional_e_funcoes(self):
        page = cx.render_caixinha_page({"aba": ["dms"]}, self.service,
                                       self.ui)
        self._assert_designed(page, "2 · DMs")
        for text in ("Mensagens diretas (DMs)", "Maria", "Oi",
                     "avatar", "unread", "Enviar",
                     "action='/caixinha/enviar-dm'",
                     "name='chat_id'", "name='client_id'",
                     "Enter envia", "Ativar avisos", "Atualizar"):
            self.assertIn(text, page)

    def test_fluxo_profissional_e_funcoes(self):
        page = cx.render_caixinha_page({"aba": ["fluxo"]},
                                       self.service, self.ui)
        self._assert_designed(page, "4 · Fluxo/Automação")
        for text in ("flow-step", "Salvar fluxo/automação",
                     "Enviar com Enter", "Automática no DM",
                     "Automática nos comentários",
                     "action='/caixinha/configuracoes'"):
            self.assertIn(text, page)
        # Fluxo/Automação é botão separado: sem contas, sem senha.
        self.assertNotIn("Contas do TikTok (multi-contas)", page)
        self.assertEqual(page.count("name='nova_senha'"), 1)

    def test_configuracoes_contas_sem_senha_nem_fluxo(self):
        page = cx.render_caixinha_page({"aba": ["configuracoes"]},
                                       self.service, self.ui)
        self._assert_designed(page, "5 · Configurações")
        self.assertIn("Contas do TikTok (multi-contas)", page)
        self.assertIn("bonequinho de usuário no topo", page)
        # Senha só no bonequinho do topo, nunca no cartão.
        self.assertEqual(page.count("name='nova_senha'"), 1)
        self.assertNotIn("Acesso ao painel (usuário e senha)", page)
        self.assertNotIn("name='auto_message_text'", page)

    def test_comentarios_profissional_e_desligado(self):
        # Automação desligada: aba viva, só mostrando sem responder.
        self.tiktok.me.return_value = {
            "profile": {"username": "gleicy.cnh"}}
        self.tiktok.user_posts.return_value = []
        page = cx.render_caixinha_page({"aba": ["comentarios"]},
                                       self.service, self.ui)
        self._assert_designed(page, "3 · Comentários")
        self.assertIn("Automação desligada — só mostrando, sem responder",
                      page)
        self.assertIn("Aguardando resposta (0)", page)
        self.assertIn("empty-icon", page)

    def test_comentarios_aparecem_na_aba_pela_conta_do_painel(self):
        self.service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
            comment_auto_keywords="kit, quero",
            comment_auto_text="Oi! Me chama no WhatsApp.")
        self.tiktok.me.return_value = {
            "profile": {"username": "gleicy.cnh"}}
        self.tiktok.user_posts.return_value = [{
            "post_id": "p1", "share_url": "https://example.invalid/v/1",
            "desc": "Vídeo do kit"}]
        self.tiktok.post_comments.return_value = [{
            "comment_id": "c1", "username": "ana",
            "nickname": "Ana", "content": "Quero o kit"}]
        # Cliente global da avulsa não pode ser usado no painel.
        with mock.patch.object(
                cx.UI, "comments",
                side_effect=AssertionError("usou cliente global")):
            page = cx.render_caixinha_page(
                {"aba": ["comentarios"]}, self.service, self.ui)
            # Leitura em segundo plano: aba abre com o banquinho e a
            # varredura registra; segunda abertura já mostra.
            self.service.wait_comment_refresh(5)
            page = cx.render_caixinha_page(
                {"aba": ["comentarios"]}, self.service, self.ui)
            self.service.wait_comment_refresh(5)
            separate = cx.render_comments_page(
                {}, self.service, self.ui)
            self.service.wait_comment_refresh(5)
        for rendered in (page, separate):
            self.assertIn("Ana (@ana)", rendered)
            self.assertIn("Quero o kit", rendered)
            self.assertIn("Vídeo do kit", rendered)
            self.assertIn("Responder comentário", rendered)
        self.assertIn("action='/caixinha/responder-comentario'", page)
        self.tiktok.user_posts.assert_called_with("gleicy.cnh", limit=100)
        self.tiktok.post_comments.assert_called_with("p1", limit=50)

    def test_comentarios_avulso_profissional_e_funcoes(self):
        data = {"username": "gleicy.cnh", "error": "", "posts": [{
            "id": "p1", "url": "https://example.invalid/v/1", "error": "",
            "comments": [{"id": "c1", "author": "ana",
                          "author_nickname": "Ana", "text": "Quero o kit"}],
        }]}
        with mock.patch.object(cx.UI, "comments", return_value=data):
            page = cx._render_comments_page({})
        for text in ("brand-mark", "Comentários recentes", "Ana",
                     "Quero o kit", "Responder comentário",
                     "action='/responder-comentario'",
                     "máximo 150 caracteres", "Atualizar agora"):
            self.assertIn(text, page)


if __name__ == "__main__":
    unittest.main()
