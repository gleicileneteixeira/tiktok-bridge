"""Modo leve extremo: DM prioridade, PC sem esquentar, sem rede."""
import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import caixinha as cx  # noqa: E402
from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.updater import recreate_payload  # noqa: E402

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
    tiktok.studio_comments.return_value = []
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot


class TestModoLeveExtremo(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok, self.chatwoot = _service()
        self.addCleanup(self.service.stop)

    def test_padrao_pausa_pesadas_mas_dm_continua(self):
        self.assertTrue(self.service.config.light_mode)
        self.assertFalse(self.service.heavy_reads_enabled())
        self.assertEqual(self.service.config.comment_poll_seconds, 3600)
        self.service.poll_comments()
        self.assertEqual(self.service.accept_message_requests_once(), 0)
        self.assertEqual(self.service.check_seen_once(), 0)
        self.tiktok.studio_comments.assert_not_called()
        self.tiktok.notifications.assert_not_called()
        self.tiktok.message_requests.assert_not_called()
        self.tiktok.chats.assert_not_called()
        # DM continua entregando no modo leve.
        self.chatwoot.ensure_conversation.return_value = 7
        self.chatwoot.create_message.return_value = {"id": 99}
        self.assertTrue(self.service.handle_dm_message(
            {"id": "0:1:2:3", "name": "Maria", "avatar": ""},
            {"id": "m1", "chat_id": "0:1:2:3", "kind": "text",
             "text": "Oi", "from_me": False}))

    def test_ligar_pesadas_persiste_e_intervalos_espacados(self):
        self.service.set_heavy_reads_enabled(True)
        self.assertTrue(self.service.heavy_reads_enabled())
        other = BridgeService(
            self.service.config, Store(self.service.config.sqlite_path),
            mock.MagicMock(), mock.MagicMock())
        self.addCleanup(other.stop)
        self.assertTrue(other.heavy_reads_enabled())
        self.assertEqual(
            inspect.signature(BridgeService.watchdog_loop)
            .parameters["interval_seconds"].default, 300)
        self.assertEqual(
            inspect.signature(BridgeService.requests_loop)
            .parameters["interval_seconds"].default, 1800)
        self.assertEqual(self.service._seen_watch_interval, 3600)
        status = self.service.light_status()
        self.assertEqual(status["comment_poll_seconds"], 3600)
        self.assertEqual(status["cpu_limit"], "0,75 CPU")

    def test_painel_mostra_modo_leve_e_botao(self):
        page = cx.render_caixinha_page(
            {"aba": ["dms"]}, self.service, cx.LocalUI(self.tiktok))
        self.assertIn("Modo leve", page)
        self.assertIn("0,75 CPU / 1,5 GB", page)
        self.assertIn("action='/leituras-pesadas'", page)
        self.assertIn("Ligar leituras pesadas", page)
        self.service.set_heavy_reads_enabled(True)
        page = cx.render_caixinha_page(
            {"aba": ["dms"]}, self.service, cx.LocalUI(self.tiktok))
        self.assertIn("Pausar leituras pesadas", page)

    def test_composes_limite_e_autostart_preservado(self):
        for rel in ("docker-compose.local.yml",
                    "instalador/windows/docker-compose.yml",
                    "instalador/docker-compose.maquina.yml"):
            text = (ROOT / rel).read_text()
            self.assertIn('cpus: "0.75"', text, rel)
            self.assertIn("mem_limit: 1536m", text, rel)
            self.assertIn("BRIDGE_LIGHT_MODE:-true", text, rel)
            self.assertIn("COMMENT_POLL_SECONDS:-3600", text, rel)
            # Início automático dela continua: não tirar restart.
            self.assertIn("restart: unless-stopped", text, rel)
        installer = (ROOT / "instalador/windows/1-INSTALAR.bat").read_text()
        self.assertIn("ligue sozinho", installer)
        self.assertIn("ligar-automatico.ps1 -Acao ligar", installer)

    def test_patch_pagina_quieta_e_pausa(self):
        patch = (ROOT / "tiksocket/patches/"
                 "0014-modo-leve-extremo.patch").read_text()
        self.assertIn("INBOX_REFRESH_SECONDS = 300.0", patch)
        self.assertIn("interval: float = 120.0", patch)
        self.assertIn("setInterval(pause, 60000)", patch)
        self.assertIn("pause_session", patch)
        self.assertIn("/session/pause", patch)
        self.assertIn('+        "--disable-extensions", "--disable-software-rasterizer"', patch)
        self.assertIn("0014-modo-leve-extremo.patch",
                      (ROOT / "tiksocket/Dockerfile").read_text())

    def test_atualizador_nao_volta_cpu_antiga(self):
        payload = recreate_payload({
            "Config": {"Image": "old", "Env": []},
            "HostConfig": {"NanoCpus": 1_500_000_000,
                           "RestartPolicy": {"Name": "unless-stopped"}},
            "NetworkSettings": {"Networks": {}},
        }, "new")
        self.assertEqual(payload["HostConfig"]["NanoCpus"], 750_000_000)
        self.assertEqual(
            payload["HostConfig"]["RestartPolicy"]["Name"],
            "unless-stopped")


if __name__ == "__main__":
    unittest.main()
