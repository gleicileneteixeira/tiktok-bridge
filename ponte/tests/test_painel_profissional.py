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
        for label in ("1 · Principal", "2 · DMs", "3 · Configurações",
                      "4 · Comentários"):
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
                     'href="/?lista=recebidas&eventos=100"',
                     'href="/?lista=enviadas&eventos=100"',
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

    def test_configuracoes_profissional_e_funcoes(self):
        page = cx.render_caixinha_page({"aba": ["configuracoes"]},
                                       self.service, self.ui)
        self._assert_designed(page, "3 · Configurações")
        for text in ("flow-step", "Salvar configurações",
                     "Enviar com Enter", "Automática no DM",
                     "Automática nos comentários",
                     "action='/caixinha/configuracoes'"):
            self.assertIn(text, page)

    def test_comentarios_profissional_e_desligado(self):
        page = cx.render_caixinha_page({"aba": ["comentarios"]},
                                       self.service, self.ui)
        self._assert_designed(page, "4 · Comentários")
        self.assertIn("Comentários desligados — a ponte está só em DM.",
                      page)
        self.assertIn("empty-icon", page)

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
