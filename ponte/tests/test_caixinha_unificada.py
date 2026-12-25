"""Caixinha unificada à ponte: um serviço só, um robô só, sem rede."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config, ConfigError  # noqa: E402
from app.server import BridgeHTTPServer  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import TikSocketError  # noqa: E402


def _service(**overrides):
    values = {
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_STATUS_TOKEN": "segredo",
        "BRIDGE_HOST": "127.0.0.1",
        "BRIDGE_PORT": "0",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
    }
    values.update(overrides)
    config = Config(values)
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.login_state.return_value = {
        "state": "open", "profile": {"username": "gleicy.cnh"}}
    tiktok.chats.return_value = [
        {"id": "0:1:2:3", "name": "Maria", "unread": 1}]
    tiktok.messages.return_value = [
        {"id": "m1", "kind": "text", "text": "Oi", "from_me": False}]
    tiktok.send_message.return_value = {"ok": True}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot, config


class _Http:
    def __init__(self, config, service):
        self.server = BridgeHTTPServer(config, service).build_server()
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result


class TestCaixinhaUnificada(unittest.TestCase):
    def test_pagina_na_ponte_com_enter_e_sem_comentarios(self):
        service, tiktok, _, config = _service()
        http = _Http(config, service)
        try:
            status, _, _ = http.request("GET", "/caixinha")
            self.assertEqual(status, 401)
            status, headers, _ = http.request(
                "GET", "/caixinha?token=segredo")
            self.assertEqual(status, 303)
            self.assertEqual(headers.get("Location"), "/caixinha")
            cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
            status, _, body = http.request(
                "GET", "/caixinha", headers={"Cookie": cookie})
            page = body.decode()
            self.assertEqual(status, 200)
            self.assertIn("Caixinha — TikTok", page)
            self.assertIn("Maria", page)
            self.assertIn("Oi", page)
            self.assertIn("1 · Principal", page)
            self.assertIn("2 · DMs", page)
            self.assertIn("3 · Configurações", page)
            self.assertIn("4 · Comentários", page)
            status, _, body = http.request(
                "GET", "/caixinha?aba=configuracoes",
                headers={"Cookie": cookie})
            page = body.decode()
            self.assertEqual(status, 200)
            self.assertIn("Enviar com Enter", page)
            self.assertIn("Mensagem automática única", page)
            status, _, body = http.request(
                "GET", "/caixinha?aba=comentarios",
                headers={"Cookie": cookie})
            self.assertEqual(status, 200)
            self.assertIn("Comentários desligados", body.decode())
            status, _, body = http.request(
                "GET", "/caixinha/comentarios", headers={"Cookie": cookie})
            self.assertEqual(status, 403)
            self.assertIn("só em DM", body.decode())
            tiktok.notifications.assert_not_called()
            tiktok.user_posts.assert_not_called()
            tiktok.post_comments.assert_not_called()
            tiktok.me.assert_not_called()
        finally:
            http.close()

    def test_envio_api_sem_duplicar_e_falha_visivel(self):
        service, tiktok, _, config = _service()
        http = _Http(config, service)
        headers = {"Authorization": "Bearer segredo",
                   "Content-Type": "application/json"}
        payload = json.dumps({
            "chat_id": "0:1:2:3", "text": "Olá", "client_id": "c1"})
        try:
            status, _, body = http.request(
                "POST", "/caixinha/api/enviar-dm",
                headers=headers, body=payload)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["ok"])
            # Clique duplo com o mesmo client_id não reenvia.
            status, _, body = http.request(
                "POST", "/caixinha/api/enviar-dm",
                headers=headers, body=payload)
            self.assertTrue(json.loads(body)["duplicado_ignorado"])
            tiktok.send_message.assert_called_once_with(
                "0:1:2:3", "Olá", client_id="c1")

            tiktok.send_message.side_effect = TikSocketError(
                502, "unavailable", "could not open chat")
            payload2 = json.dumps({
                "chat_id": "0:1:2:3", "text": "Oi de novo",
                "client_id": "c2"})
            status, _, body = http.request(
                "POST", "/caixinha/api/enviar-dm",
                headers=headers, body=payload2)
            self.assertEqual(status, 502)
            result = json.loads(body)
            self.assertFalse(result["ok"])
            self.assertIn("could not open chat", result["erro"])
        finally:
            http.close()

    def test_configuracoes_enter_e_automatica_150(self):
        service, _, _, _ = _service()
        settings = service.update_caixinha_settings(
            enter_to_send=False, auto_enabled=True,
            auto_text="Oi! Já te respondo.")
        self.assertFalse(settings["enter_to_send"])
        self.assertTrue(settings["auto_message_enabled"])
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(True, True, "x" * 151)
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(True, True, "  ")
        with self.assertRaises(ConfigError):
            _service(AUTO_MESSAGE_TEXT="x" * 151)

    def test_automatica_uma_vez_por_conversa(self):
        service, tiktok, _, _ = _service()
        service.update_caixinha_settings(True, True, "Oi! Já te respondo.")
        service._maybe_auto_message("0:1:2:3")
        service._maybe_auto_message("0:1:2:3")
        tiktok.send_message.assert_called_once()
        self.assertEqual(
            tiktok.send_message.call_args[0][:2],
            ("0:1:2:3", "Oi! Já te respondo."))

    def test_eventos_mesma_escuta_sem_segundo_listener(self):
        service, _, chatwoot, _ = _service()
        chatwoot.ensure_conversation.return_value = 7
        chatwoot.create_message.return_value = {"id": 99}
        service.handle_event("messages.upsert", {
            "chat": {"id": "0:1:2:3", "name": "Maria"},
            "messages": [{"id": "m9", "chat_id": "0:1:2:3",
                          "kind": "text", "text": "Nova",
                          "from_me": False}],
        })
        seq, eventos = service.caixinha_events(0)
        self.assertEqual(seq, 1)
        self.assertEqual(eventos[0]["chat_name"], "Maria")
        self.assertEqual(eventos[0]["text"], "Nova")

    def test_form_enviar_e_salvar_configuracoes(self):
        service, tiktok, _, config = _service()
        http = _Http(config, service)
        headers = {"Authorization": "Bearer segredo",
                   "Content-Type": "application/x-www-form-urlencoded"}
        try:
            body = urllib.parse.urlencode({
                "chat_id": "0:1:2:3", "text": "Pelo formulário",
                "client_id": "form-1"})
            status, headers_out, _ = http.request(
                "POST", "/caixinha/enviar-dm", headers=headers, body=body)
            self.assertEqual(status, 303)
            self.assertIn("aviso=DM+enviada", headers_out.get("Location", ""))
            tiktok.send_message.assert_called_once()

            body = urllib.parse.urlencode({
                "auto_message_enabled": "1",
                "auto_message_text": "x" * 151})
            status, headers_out, _ = http.request(
                "POST", "/caixinha/configuracoes",
                headers=headers, body=body)
            self.assertEqual(status, 303)
            self.assertIn("erro=", headers_out.get("Location", ""))
        finally:
            http.close()


if __name__ == "__main__":
    unittest.main()
