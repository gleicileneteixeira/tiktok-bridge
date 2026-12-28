"""Últimos eventos estilo Portainer: filtro 10/100/1000, sem rede."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.server import render_status_page  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


def _service(total=250):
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
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    for i in range(1, total + 1):
        service.recent_lines.append(f"2026-12-26 16:00:00 evento-{i:04d}")
    return service


class TestEventosFiltro(unittest.TestCase):
    def setUp(self):
        self.service = _service()
        self.addCleanup(self.service.stop)
        self.view = {"state": "open",
                     "profile": {"username": "gleicy.cnh"}}

    def _page(self, **kw):
        return render_status_page(self.service, self.view, "", **kw)

    def test_botoes_10_100_1000_e_padrao_10(self):
        page = self._page()
        for valor in (10, 100, 1000):
            self.assertIn(f'href="/?eventos={valor}#eventos">'
                          f'Últimos {valor}</a>', page)
        self.assertIn('class="chip active" aria-current="true" '
                      'href="/?eventos=10#eventos"', page)
        self.assertIn("Mostrando 10 de 250 evento(s) guardado(s)", page)
        self.assertIn("evento-0250", page)       # mais novo primeiro
        self.assertIn("evento-0241", page)
        self.assertNotIn("evento-0240", page)
        self.assertLess(page.index("evento-0250"),
                        page.index("evento-0241"))
        self.assertIn('id="eventos"', page)
        self.assertIn('class="log-wrap"', page)

    def test_trocar_para_100_e_1000(self):
        page = self._page(eventos=100)
        self.assertIn("Mostrando 100 de 250", page)
        self.assertIn("evento-0151", page)
        self.assertNotIn("evento-0150", page)
        self.assertIn('class="chip active" aria-current="true" '
                      'href="/?eventos=100#eventos"', page)
        page = self._page(eventos="1000")
        self.assertIn("Mostrando 250 de 250", page)
        self.assertIn("evento-0001", page)

    def test_valor_invalido_volta_para_10(self):
        for ruim in ("abc", 7, None, ""):
            page = self._page(eventos=ruim)
            self.assertIn("Mostrando 10 de 250", page)

    def test_guarda_ate_1000_eventos(self):
        self.assertEqual(self.service.recent_lines.maxlen, 1000)
        for i in range(2000):
            self.service.recent_lines.append(f"extra-{i}")
        self.assertEqual(len(self.service.recent_lines), 1000)

    def test_preserva_lista_e_filtro_ao_trocar(self):
        page = self._page(lista="recebidas", filtro="respondidas",
                          eventos=10)
        self.assertIn('href="/?lista=recebidas&filtro=respondidas'
                      '&eventos=100#eventos"', page)
        self.assertIn('href="/?lista=recebidas&filtro=todas'
                      '&eventos=10"', page)
        self.assertIn('href="/?eventos=10">Atualizar</a>', page)


if __name__ == "__main__":
    unittest.main()
