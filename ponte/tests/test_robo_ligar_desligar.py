"""Botão desligar/ligar robô: para tudo sem apagar sessão, sem rede."""
import http.client
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import caixinha as cx  # noqa: E402
from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer, render_status_page  # noqa: E402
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
    return service, tiktok, config


class TestRoboLigarDesligar(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok, self.config = _service()
        self.addCleanup(self.service.stop)

    def test_desligar_para_tudo_sem_apagar_sessao(self):
        self.assertTrue(self.service.robot_enabled())
        self.service.set_robot_enabled(False)
        self.assertFalse(self.service.robot_enabled())
        # Desligar fecha a página escondida, sem logout/exclusão.
        self.tiktok.pause_session.assert_called_once()
        # Envio pelo painel: falha visível, sem enviar.
        result = self.service.send_dm_from_caixinha("0:1:2:3", "Oi", "c1")
        self.assertFalse(result["ok"])
        self.assertIn("desligado no painel", result["erro"])
        self.tiktok.send_message.assert_not_called()
        # Resync/vigia/automática/evento: nada consulta o TikTok.
        self.service.resync(force=True)
        self.assertEqual(self.service.scan_auto_message_backlog(), 0)
        self.service.handle_event("_connected", {})
        self.tiktok.chats.assert_not_called()
        # Página de status não acorda o TikTok desligado.
        view = self.service.login_display()
        self.assertEqual(view["state"], "desligado")
        self.assertFalse(view["robot_enabled"])
        self.tiktok.login_state.assert_not_called()
        # Persiste: nova instância na mesma base continua desligada.
        other = BridgeService(self.config,
                              Store(self.config.sqlite_path),
                              mock.MagicMock(), mock.MagicMock())
        self.assertFalse(other.robot_enabled())
        other.stop()

    def test_ligar_retoma_e_sincroniza(self):
        self.service.set_robot_enabled(False)
        self.service.set_robot_enabled(True)
        self.assertTrue(self.service.robot_enabled())
        for _ in range(50):
            if self.tiktok.chats.called:
                break
            time.sleep(0.05)
        self.tiktok.chats.assert_called()  # resync do que chegou
        self.tiktok.send_message.assert_not_called()

    def test_botao_em_todas_as_abas(self):
        ui = cx.LocalUI(self.tiktok)
        principal = render_status_page(
            self.service,
            {"state": "open", "profile": {"username": "gleicy.cnh"}}, "")
        self.assertIn("Desligar robô", principal)
        self.assertIn("action='/robo'", principal)
        for aba in ("dms", "configuracoes", "comentarios"):
            page = cx.render_caixinha_page({"aba": [aba]},
                                           self.service, ui)
            self.assertIn("Desligar robô", page, aba)
            self.assertIn("action='/robo'", page, aba)
        self.service.set_robot_enabled(False)
        principal = render_status_page(
            self.service, {"state": "desligado"}, "")
        self.assertIn("Ligar robô", principal)
        self.assertIn("sessão continua guardada", principal)
        self.assertNotIn("Pedir QR", principal)
        page = cx.render_caixinha_page({"aba": ["dms"]},
                                       self.service, ui)
        self.assertIn("Ligar robô", page)
        self.assertIn("Robô desligado — sessão guardada", page)

    def test_post_robo_autenticado_e_volta(self):
        server = BridgeHTTPServer(self.config, self.service).build_server()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(path, body, headers=None):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", server.server_port, timeout=5)
                conn.request("POST", path, body=body, headers=headers or {})
                resp = conn.getresponse()
                resp.read()
                out = (resp.status, dict(resp.getheaders()))
                conn.close()
                return out

            body = urllib.parse.urlencode(
                {"enabled": "0", "voltar": "/caixinha?aba=dms"})
            status, _ = post("/robo", body)
            self.assertEqual(status, 401)
            self.assertTrue(self.service.robot_enabled())
            status, headers = post(
                "/robo", body,
                {"Authorization": "Bearer segredo",
                 "Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(status, 303)
            self.assertIn("/caixinha?aba=dms", headers.get("Location", ""))
            self.assertFalse(self.service.robot_enabled())
            self.tiktok.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
