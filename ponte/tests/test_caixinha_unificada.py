"""Caixinha unificada à ponte: um serviço só, um robô só, sem rede."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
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
            status, headers, _ = http.request("GET", "/caixinha")
            self.assertEqual(status, 303)
            self.assertTrue(
                headers.get("Location", "").startswith("/entrar"))
            status, headers, _ = http.request(
                "POST", "/entrar",
                headers={"Content-Type":
                         "application/x-www-form-urlencoded"},
                body=b"usuario=admin&senha=adminadmin"
                     b"&next=%2Fcaixinha")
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
            self.assertIn("4 · Fluxo/Automação", page)
            self.assertIn("5 · Configurações", page)
            self.assertIn("3 · Comentários", page)
            self.assertIn("user-menu", page)
            status, _, body = http.request(
                "GET", "/caixinha?aba=fluxo",
                headers={"Cookie": cookie})
            page = body.decode()
            self.assertEqual(status, 200)
            self.assertIn("Enviar com Enter", page)
            self.assertIn("se ninguém responder dentro do prazo", page)
            status, _, body = http.request(
                "GET", "/caixinha?aba=comentarios",
                headers={"Cookie": cookie})
            self.assertEqual(status, 200)
            self.assertIn("Automação desligada — só mostrando, sem responder", body.decode())
            status, _, body = http.request(
                "GET", "/caixinha/comentarios", headers={"Cookie": cookie})
            self.assertEqual(status, 200)
            self.assertIn("Automação desligada", body.decode())
            # Modo leve padrão: abrir a aba não lê em fundo nem
            # esquenta o PC; só o botão manual/ligar pesadas lê.
            service.wait_comment_refresh(5)
            tiktok.notifications.assert_not_called()
            self.assertIn("Modo leve", body.decode())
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
            auto_text="Oi! Chama no WhatsApp.\nOi! Te atendo melhor lá.",
            auto_delay_minutes=5, auto_cooldown_minutes=60)
        self.assertFalse(settings["enter_to_send"])
        self.assertTrue(settings["auto_message_enabled"])
        self.assertEqual(len(settings["auto_message_texts"]), 2)
        self.assertEqual(settings["auto_message_delay_minutes"], 5)
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(True, True, "x" * 151)
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(True, True, "  ")
        with self.assertRaises(ConfigError):
            _service(AUTO_MESSAGE_TEXTS="x" * 151)
        service.stop()

    def test_automatica_espera_e_cancela_se_responder(self):
        service, tiktok, _, _ = _service(
            AUTO_MESSAGE_DELAY_SECONDS="0.05",
            AUTO_MESSAGE_MIN_INTERVAL_SECONDS="0")
        service.update_caixinha_settings(
            True, True, "Versão um WhatsApp\nVersão dois WhatsApp")
        service._schedule_auto_message("0:1:2:3")
        service._schedule_auto_message("0:1:2:3")  # não duplica/reset
        time.sleep(0.15)
        tiktok.send_message.assert_called_once()
        self.assertIn(tiktok.send_message.call_args[0][1],
                      ("Versão um WhatsApp", "Versão dois WhatsApp"))
        # Novo episódio dentro do cooldown não vira rajada.
        service._schedule_auto_message("0:1:2:3")
        time.sleep(0.12)
        tiktok.send_message.assert_called_once()
        service.stop()
        # Resposta humana antes do prazo cancela.
        service, tiktok, _, _ = _service(
            AUTO_MESSAGE_DELAY_SECONDS="0.05",
            AUTO_MESSAGE_MIN_INTERVAL_SECONDS="0")
        service.update_caixinha_settings(True, True, "Chama no WhatsApp")
        service._schedule_auto_message("0:1:2:3")
        service.handle_event("messages.upsert", {
            "chat": {"id": "0:1:2:3", "name": "Maria"},
            "messages": [{"id": "me1", "chat_id": "0:1:2:3",
                          "kind": "text", "text": "Oi!", "from_me": True}]})
        time.sleep(0.12)
        tiktok.send_message.assert_not_called()
        service.stop()

    def test_backlog_todo_mundo_aguardando(self):
        service, tiktok, _, _ = _service(
            AUTO_MESSAGE_DELAY_SECONDS="0.05",
            AUTO_MESSAGE_MIN_INTERVAL_SECONDS="0.03")
        service.update_caixinha_settings(True, True, "Chama no WhatsApp")
        time.sleep(0.15)  # varredura ao ligar inclui a conversa padrão
        tiktok.send_message.reset_mock()
        chats = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
        tiktok.messages.side_effect = lambda cid: [
            {"id": cid + "1", "from_me": cid == "c", "text": "oi",
             "at": time.time() - 60}]
        self.assertEqual(service.scan_auto_message_backlog(chats), 2)
        # Rescan não reseta nem duplica quem já aguarda.
        self.assertEqual(service.scan_auto_message_backlog(chats), 0)
        time.sleep(0.25)
        sent = [c[0][0] for c in tiktok.send_message.call_args_list]
        self.assertEqual(sorted(sent), ["a", "b"])
        service.stop()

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
