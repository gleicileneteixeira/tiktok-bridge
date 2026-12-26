"""Símbolo real do TikTok e clique confiável na lista de DMs, sem rede."""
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

CHATS = [
    {"id": "0:1:2:3", "name": "Lucas", "unread": 0},
    {"id": "0:1:2:4", "name": "Promoções", "unread": 2},
    {"id": "0:1:2:5", "name": "user312", "unread": 0},
]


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
    tiktok.chats.return_value = [dict(c) for c in CHATS]
    tiktok.messages.side_effect = lambda chat_id: [{
        "id": f"m-{chat_id}", "kind": "text",
        "text": f"mensagem de {chat_id}", "from_me": False}]
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok


class TestSimboloTikTokECliqueDMs(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok = _service()
        self.addCleanup(self.service.stop)
        self.ui = cx.LocalUI(self.tiktok)

    def _dms(self, chat=None):
        params = {"aba": ["dms"]}
        if chat:
            params["chat"] = [chat]
        return cx.render_caixinha_page(params, self.service, self.ui)

    def test_simbolo_oficial_no_topo_e_favicon_sem_nota_generica(self):
        for page in (self._dms(),
                     cx.render_caixinha_page(
                         {"aba": ["comentarios"]}, self.service, self.ui),
                     render_status_page(
                         self.service,
                         {"state": "open",
                          "profile": {"username": "gleicy.cnh"}}, "")):
            self.assertNotIn("♪", page)
            self.assertIn("class='tiktok-logo'", page)
            self.assertIn("aria-label='TikTok'", page)
            self.assertIn("fill='#25F4EE'", page)   # ciano oficial
            self.assertIn("fill='#FE2C55'", page)   # vermelho oficial
            self.assertIn("fill='#fff'", page)      # nota branca por cima
            self.assertIn(cx._TIKTOK_PATH, page)
            self.assertIn("rel='icon'", page)
            self.assertIn("background:#000", page)  # preto do aplicativo

    def test_linha_inteira_clicavel_e_nada_por_cima(self):
        page = self._dms()
        # Estrutura: lista própria rolável acima da coluna de mensagens.
        self.assertIn("<div class='chat-list'>", page)
        self.assertIn("<div class='msgs-col'>", page)
        # Área clicável: linha inteira, filhos não roubam o clique.
        for css in (".chat > * { pointer-events:none; }",
                    "min-height:58px", "cursor:pointer",
                    "touch-action:manipulation",
                    ".chat-list { position:relative; z-index:2;",
                    "overflow-y:auto",
                    ".msgs-col { position:relative; z-index:1;",
                    ".card::before", "pointer-events:none; }",
                    ".popup-inbox { position:fixed;",
                    ".popup { pointer-events:auto;"):
            self.assertIn(css, page)
        # Caixa de pop-ups vazia não bloqueia clique embaixo dela.
        popup_css = page.split(".popup-inbox {", 1)[1].split("}", 1)[0]
        self.assertIn("pointer-events:none", popup_css)
        # Cada conversa é um link próprio com o id dela.
        for chat in CHATS:
            self.assertIn(
                f"href='/caixinha?aba=dms&chat="
                f"{chat['id'].replace(':', '%3A')}'", page)
            self.assertIn(chat["name"], page)

    def test_clicar_na_de_baixo_troca_a_conversa(self):
        page = self._dms()
        self.assertIn("class='chat active' aria-current='true' "
                      "href='/caixinha?aba=dms&chat=0%3A1%3A2%3A4'", page)
        # Clica na terceira (a de baixo): ela vira a ativa e as
        # mensagens dela aparecem.
        page = self._dms("0:1:2:5")
        self.assertIn("class='chat active' aria-current='true' "
                      "href='/caixinha?aba=dms&chat=0%3A1%3A2%3A5'", page)
        self.assertIn("mensagem de 0:1:2:5", page)
        self.assertNotIn("class='chat active' aria-current='true' "
                         "href='/caixinha?aba=dms&chat=0%3A1%3A2%3A4'", page)
        # E volta para a primeira sem depender de sorte.
        page = self._dms("0:1:2:3")
        self.assertIn("mensagem de 0:1:2:3", page)
        # Trocar de conversa não relê a lista inteira no TikTok
        # (cache curto): só a primeira abertura leu.
        self.assertEqual(self.tiktok.chats.call_count, 1)

    def test_clique_marca_na_hora_e_rola_ate_a_aberta(self):
        page = self._dms("0:1:2:5")
        self.assertIn("querySelector('.chat-list')", page)
        self.assertIn("closest('a.chat')", page)
        self.assertIn("scrollIntoView({block:'nearest'})", page)


if __name__ == "__main__":
    unittest.main()
