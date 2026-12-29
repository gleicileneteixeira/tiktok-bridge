"""Automática DM (primeira/cada mensagem) e comentários por palavra-chave.

Sem rede. Comentários: ligar a automática no painel liga a varredura
mesmo com COMMENTS_ENABLED=false e responde direto, sem ATTO.
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config, parse_keywords  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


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
        "AUTO_MESSAGE_DELAY_SECONDS": "0.05",
        "AUTO_MESSAGE_MIN_INTERVAL_SECONDS": "0",
    }
    values.update(overrides)
    config = Config(values)
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.login_state.return_value = {
        "state": "open", "profile": {"username": "gleicy.cnh"}}
    tiktok.chats.return_value = []
    tiktok.messages.return_value = []
    tiktok.send_message.return_value = {"ok": True}
    chatwoot.ensure_conversation.return_value = 7
    chatwoot.create_message.return_value = {"id": 99}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok


def _enable(service, mode, cooldown=0):
    return service.update_caixinha_settings(
        True, True, "Chama no WhatsApp", auto_delay_minutes=5,
        auto_cooldown_minutes=cooldown, auto_mode=mode)


class TestAutomaticaDMOpcoes(unittest.TestCase):
    def test_primeira_so_uma_vez_na_conversa(self):
        service, tiktok = _service()
        _enable(service, "primeira")
        self.assertTrue(service._schedule_auto_message(
            "c1", episode="m1", is_first=True))
        time.sleep(0.15)
        tiktok.send_message.assert_called_once()
        # Segunda mensagem da mesma conversa: nunca mais.
        self.assertFalse(service._schedule_auto_message(
            "c1", episode="m2", is_first=False))
        time.sleep(0.12)
        tiktok.send_message.assert_called_once()
        service.stop()

    def test_primeira_conversa_antiga_nao_dispara_no_backlog(self):
        service, tiktok = _service()
        _enable(service, "primeira")
        chats = [{"id": "velha"}, {"id": "nova"}]
        agora = time.time()
        tiktok.messages.side_effect = lambda cid: (
            [{"id": "a", "from_me": False, "text": "oi",
              "at": agora - 30 * 24 * 3600},
             {"id": "b", "from_me": False, "text": "quero",
              "at": agora - 30 * 24 * 3600 + 60}]
            if cid == "velha" else
            [{"id": "c", "from_me": False, "text": "oi",
              "at": agora - 60}])
        self.assertEqual(service.scan_auto_message_backlog(chats), 1)
        time.sleep(0.15)
        sent = [c[0][0] for c in tiktok.send_message.call_args_list]
        self.assertEqual(sent, ["nova"])
        service.stop()

    def test_cada_mensagem_novo_episodio_dispara_de_novo(self):
        service, tiktok = _service()
        _enable(service, "cada_mensagem", cooldown=0)
        self.assertTrue(service._schedule_auto_message("c1", episode="m1"))
        time.sleep(0.15)
        self.assertTrue(service._schedule_auto_message("c1", episode="m2"))
        time.sleep(0.15)
        self.assertEqual(tiktok.send_message.call_count, 2)
        # Replay do mesmo episódio não duplica.
        self.assertFalse(service._schedule_auto_message("c1", episode="m2"))
        service.stop()

    def test_cada_mensagem_respeita_cooldown(self):
        service, tiktok = _service()
        _enable(service, "cada_mensagem", cooldown=60)
        service._schedule_auto_message("c1", episode="m1")
        time.sleep(0.15)
        tiktok.send_message.assert_called_once()
        # Dentro do cooldown agenda para depois, não dispara já.
        service._schedule_auto_message("c1", episode="m2")
        time.sleep(0.12)
        tiktok.send_message.assert_called_once()
        service.stop()

    def test_desconectado_no_disparo_adiada_nao_some(self):
        service, tiktok = _service()
        _enable(service, "cada_mensagem", cooldown=0)
        service._schedule_auto_message("c1", episode="m1")
        with mock.patch.object(service.guard, "allow_query",
                               return_value=False):
            time.sleep(0.15)
        tiktok.send_message.assert_not_called()
        # Temporizador de nova tentativa continua pendente.
        self.assertIn("c1", service._auto_timers)
        service.stop()

    def test_env_false_nao_trava_dm_nem_comentarios_na_tela(self):
        service, _ = _service(
            AUTO_MESSAGE_ENABLED="false", COMMENTS_ENABLED="false")
        # Nasce desligada, mas salvar na tela liga as duas de uma vez
        # (antes o erro da trava impedia salvar até os comentários).
        self.assertFalse(
            service.caixinha_settings()["auto_message_enabled"])
        settings = service.update_caixinha_settings(
            True, True, "Chama no WhatsApp", auto_mode="primeira",
            comment_auto_enabled=True, comment_auto_period_days=0,
            comment_auto_keywords="kit, quero",
            comment_auto_text="Oi! Me chama no WhatsApp.")
        self.assertTrue(settings["auto_message_enabled"])
        self.assertTrue(settings["comment_auto_enabled"])
        self.assertTrue(settings["comments_enabled"])
        service.stop()


class TestAutomaticaComentarios(unittest.TestCase):
    def test_parse_varias_palavras(self):
        self.assertEqual(
            parse_keywords("kit, preço\nvalor; quero|#cnh"),
            ["kit", "preço", "valor", "quero", "cnh"])

    def test_match_palavra_inteira_sem_acento(self):
        match = BridgeService._comment_keyword_match
        self.assertEqual(match("Quero o KIT!", ["kit"]), "kit")
        self.assertEqual(match("qual o preco?", ["preço"]), "preço")
        self.assertEqual(match("kitchen sink", ["kit"]), "")
        self.assertEqual(match("só passando", ["kit", "valor"]), "")

    def _comment_service(self, comments_enabled):
        service, tiktok = _service(
            COMMENTS_ENABLED="true" if comments_enabled else "false")
        service._comments_bootstrapped = True
        service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
            comment_auto_keywords="kit, preço, valor",
            comment_auto_text="Oi! Me chama no WhatsApp 31 99177-7947.")
        return service, tiktok

    def test_painel_liga_mesmo_com_flag_env_false(self):
        service, tiktok = self._comment_service(comments_enabled=False)
        settings = service.caixinha_settings()
        self.assertTrue(settings["comment_auto_enabled"])
        # Flag do ambiente continua false, mas o painel manda.
        self.assertFalse(service.config.comments_enabled)
        self.assertTrue(settings["comments_enabled"])
        self.assertTrue(service.comments_enabled)
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero o kit"},
            "post1", None)
        tiktok.reply_comment.assert_called_once()
        service.chatwoot.ensure_contact.assert_not_called()
        service.chatwoot.ensure_conversation.assert_not_called()
        service.chatwoot.create_message.assert_not_called()
        # Desligar no painel para a automática, leitura continua viva.
        service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=False,
            comment_auto_keywords="kit", comment_auto_text="Oi")
        self.assertFalse(service.comment_auto_enabled)
        self.assertTrue(service.comments_enabled)
        service.stop()

    def test_com_varredura_ligada_responde_uma_vez_por_pessoa_video(self):
        service, tiktok = self._comment_service(comments_enabled=True)
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "qual o preço?"},
            "post1", None)
        tiktok.reply_comment.assert_called_once()
        post_id, comment_id, reply = tiktok.reply_comment.call_args[0]
        self.assertEqual((post_id, comment_id), ("post1", "cm1"))
        self.assertIn("@maria", reply)
        self.assertLessEqual(len(reply), 150)
        # Mesmo comentário de novo e outro da mesma pessoa no vídeo: não.
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "qual o preço?"},
            "post1", None)
        service.handle_comment(
            {"id": "cm2", "author": "maria", "text": "quero o kit"},
            "post1", None)
        # Sem palavra-chave e comentário próprio: não.
        service.handle_comment(
            {"id": "cm3", "author": "joana", "text": "lindo!"},
            "post1", None)
        service._my_username = "gleicy.cnh"
        service.handle_comment(
            {"id": "cm4", "author": "gleicy.cnh", "text": "kit"},
            "post1", None)
        tiktok.reply_comment.assert_called_once()
        service.stop()

    def test_ligar_sem_palavra_ou_resposta_falha_visivel(self):
        service, _ = _service()
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(
                True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
                comment_auto_keywords="", comment_auto_text="Oi")
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(
                True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
                comment_auto_keywords="kit", comment_auto_text="x" * 151)
        service.stop()


if __name__ == "__main__":
    unittest.main()
