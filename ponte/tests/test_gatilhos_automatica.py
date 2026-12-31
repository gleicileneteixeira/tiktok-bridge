"""Gatilhos/tempo/filtros da automática + comentário direto sem ATTO.

Sem rede. Comentários seguem desligados em produção: aqui a varredura
só é ligada em teste para provar o caminho; ligar a opção na tela
continua não religando nada.
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.triggers import is_ignored, match_trigger, parse_ignore_list  # noqa: E402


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
    return service, tiktok, chatwoot


def _enable_dm(service, **options):
    options.setdefault("auto_cooldown_minutes", 0)
    return service.update_caixinha_settings(
        True, True, "Chama no WhatsApp", auto_delay_minutes=5, **options)


class TestMatchTrigger(unittest.TestCase):
    def test_todas_contem_igual_comeca_termina(self):
        self.assertEqual(match_trigger("qualquer", "todas"), "todas")
        self.assertEqual(
            match_trigger("quero um orçamento", "contem", ["orçamento"]),
            "orçamento")
        self.assertEqual(match_trigger("orcamento!", "contem", ["orçamento"]),
                         "orçamento")
        self.assertEqual(match_trigger("orçamentos", "contem", ["orçamento"]), "")
        self.assertEqual(match_trigger("Menu!", "igual", ["menu"]), "menu")
        self.assertEqual(match_trigger("menu por favor", "igual", ["menu"]), "")
        self.assertEqual(
            match_trigger("oi, tudo bem?", "comeca", ["oi"]), "oi")
        self.assertEqual(match_trigger("fala oi", "comeca", ["oi"]), "")
        self.assertEqual(
            match_trigger("quero o kit", "termina", ["kit"]), "kit")
        self.assertEqual(match_trigger("kit quero", "termina", ["kit"]), "")

    def test_regex_e_aliases(self):
        self.assertTrue(match_trigger("OLÁ!", "regex", (), r"(?i)(oi|olá|menu)"))
        self.assertEqual(match_trigger("tchau", "regex", (), r"(?i)(oi|olá)"), "")
        self.assertEqual(match_trigger("menu", "equals", ["menu"]), "menu")
        self.assertEqual(match_trigger("x", "all"), "todas")
        self.assertEqual(match_trigger("x", "regex", (), "[invalida"), "")

    def test_ignore_ids_e_arroba(self):
        lista = parse_ignore_list("@Maria\n12345, @joao")
        self.assertEqual(lista, ["maria", "12345", "joao"])
        self.assertTrue(is_ignored(("c1", "@MARIA"), lista))
        self.assertTrue(is_ignored(("12345",), lista))
        self.assertFalse(is_ignored(("c9", "ana"), lista))


class TestGatilhoDM(unittest.TestCase):
    def test_contem_so_dispara_com_palavra(self):
        service, tiktok, _ = _service()
        _enable_dm(service, auto_trigger_type="contem",
                   auto_trigger_keywords="kit, preço")
        self.assertFalse(service._schedule_auto_message(
            "c1", episode="m1", text="só passando"))
        self.assertTrue(service._schedule_auto_message(
            "c1", episode="m2", text="qual o preço?"))
        time.sleep(0.15)
        tiktok.send_message.assert_called_once()
        service.stop()

    def test_desconhecida_quando_nao_casa(self):
        service, tiktok, _ = _service()
        _enable_dm(service, auto_trigger_type="igual",
                   auto_trigger_keywords="menu",
                   auto_unknown_text="Não entendi, chama no WhatsApp")
        self.assertTrue(service._schedule_auto_message(
            "c1", episode="m1", text="blablabla"))
        time.sleep(0.15)
        sent_text = tiktok.send_message.call_args[0][1]
        self.assertIn("Não entendi", sent_text)
        service.stop()

    def test_palavra_saida_pausa_e_ignorado_nao_agenda(self):
        service, tiktok, _ = _service()
        _enable_dm(service, auto_finish_keywords="#sair, atendente",
                   auto_ignore_list="@maria")
        self.assertFalse(service._schedule_auto_message(
            "c1", episode="m1", text="oi", identifiers=("@maria",)))
        self.assertTrue(service._schedule_auto_message(
            "c2", episode="m1", text="oi"))
        self.assertFalse(service._schedule_auto_message(
            "c2", episode="m2", text="quero #sair"))
        self.assertNotIn("c2", service._auto_timers)
        self.assertFalse(service._schedule_auto_message(
            "c2", episode="m3", text="oi de novo"))
        time.sleep(0.15)
        tiktok.send_message.assert_not_called()
        service.stop()

    def test_regex_invalida_falha_visivel_ao_salvar(self):
        service, _, _ = _service()
        with self.assertRaises(ValueError):
            _enable_dm(service, auto_trigger_type="regex",
                       auto_trigger_regex="[invalida")
        with self.assertRaises(ValueError):
            _enable_dm(service, auto_trigger_type="contem",
                       auto_trigger_keywords="")
        service.stop()

    def test_debounce_junta_mensagens_curtas(self):
        service, tiktok, _ = _service()
        _enable_dm(service, auto_debounce_seconds=0.25)
        service._schedule_auto_message("c1", episode="m1", text="oi")
        time.sleep(0.1)
        service._schedule_auto_message("c1", episode="m2", text="quero")
        time.sleep(0.15)
        # Ainda dentro do debounce da última: nada enviado.
        tiktok.send_message.assert_not_called()
        time.sleep(0.3)
        tiktok.send_message.assert_called_once()
        service.stop()

    def test_expirar_recomeca_sessao_e_keep_open_desligado_encerra(self):
        service, tiktok, _ = _service()
        _enable_dm(service, auto_mode="primeira", auto_keep_open=False,
                   auto_expire_minutes=60)
        service._schedule_auto_message(
            "c1", episode="m1", text="oi", is_first=True)
        time.sleep(0.15)
        tiktok.send_message.assert_called_once()
        # Encerrada (keep_open desligado): não agenda de novo...
        self.assertFalse(service._schedule_auto_message(
            "c1", episode="m2", text="oi"))
        # ...até a sessão expirar: atividade velha recomeça do zero.
        service.store.set_state(
            "auto_session_activity:c1", str(time.time() - 7200))
        service.store.set_state(
            "auto_session_paused:c1", str(time.time() - 7200))
        self.assertTrue(service._schedule_auto_message(
            "c1", episode="m3", text="oi", is_first=True))
        service.stop()

    def test_stop_bot_e_listening_from_me(self):
        service, tiktok, _ = _service()
        _enable_dm(service, auto_stop_bot_from_me=True)
        service._schedule_auto_message("c1", episode="m1", text="oi")
        service._human_replied("c1", "já te respondo")
        self.assertNotIn("c1", service._auto_timers)
        # Stop desligado: minha resposta não cancela a pendente.
        _enable_dm(service, auto_stop_bot_from_me=False)
        service._schedule_auto_message("c2", episode="m1", text="oi")
        service._human_replied("c2", "oi sou eu")
        self.assertIn("c2", service._auto_timers)
        # Listening ligado + palavra de saída minha pausa a sessão.
        _enable_dm(service, auto_stop_bot_from_me=False,
                   auto_listening_from_me=True,
                   auto_finish_keywords="#parar")
        service._human_replied("c2", "#parar")
        self.assertNotIn("c2", service._auto_timers)
        self.assertFalse(service._schedule_auto_message(
            "c2", episode="m9", text="oi"))
        service.stop()


class TestComentarioDiretoSemATTO(unittest.TestCase):
    def _comment_service(self, **options):
        service, tiktok, chatwoot = _service(COMMENTS_ENABLED="true")
        service._comments_bootstrapped = True
        service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
            comment_auto_keywords="kit, preço",
            comment_auto_text="Oi! Me chama no WhatsApp 31 99177-7947.",
            **options)
        return service, tiktok, chatwoot

    def test_responde_direto_sem_criar_conversa(self):
        service, tiktok, chatwoot = self._comment_service()
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero o kit"},
            "post1", "https://tiktok.exemplo/post1")
        tiktok.reply_comment.assert_called_once()
        # Nenhuma conversa/contato/mensagem criada no ATTO.
        chatwoot.ensure_contact.assert_not_called()
        chatwoot.ensure_conversation.assert_not_called()
        chatwoot.create_message.assert_not_called()
        service.stop()

    def test_sem_gatilho_nao_vai_para_o_atto(self):
        service, tiktok, chatwoot = self._comment_service()
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "lindo vídeo!"},
            "post1", None)
        tiktok.reply_comment.assert_not_called()
        chatwoot.ensure_contact.assert_not_called()
        chatwoot.ensure_conversation.assert_not_called()
        chatwoot.create_message.assert_not_called()
        service.stop()

    def test_gatilho_igual_e_ignorado(self):
        service, tiktok, chatwoot = self._comment_service(
            comment_trigger_type="igual", auto_ignore_list="@joao")
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero kit"},
            "post1", None)
        tiktok.reply_comment.assert_not_called()
        service.handle_comment(
            {"id": "cm2", "author": "joao", "text": "kit"},
            "post1", None)
        tiktok.reply_comment.assert_not_called()
        service.handle_comment(
            {"id": "cm3", "author": "ana", "text": "KIT"},
            "post1", None)
        tiktok.reply_comment.assert_called_once()
        service.stop()

    def test_painel_liga_sem_flag_env_e_sem_atto(self):
        service, tiktok, chatwoot = _service()  # COMMENTS_ENABLED=false
        service._comments_bootstrapped = True
        service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
            comment_auto_keywords="kit",
            comment_auto_text="Oi! WhatsApp 31 99177-7947.")
        # COMMENTS_ENABLED=false, mas ligou no painel: plano existe,
        # responde direto e nada é criado no ATTO.
        self.assertIsNotNone(service._comment_auto_plan(
            {"id": "cm1", "author": "maria", "text": "kit"}, "post1"))
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "kit"}, "post1", None)
        tiktok.reply_comment.assert_called_once()
        chatwoot.ensure_contact.assert_not_called()
        chatwoot.ensure_conversation.assert_not_called()
        chatwoot.create_message.assert_not_called()
        service.stop()


class TestPainelFluxos(unittest.TestCase):
    def test_fluxo_mostra_fluxo_e_campos(self):
        from app.caixinha import render_caixinha_page
        service, _, _ = _service()
        _enable_dm(service)
        html = render_caixinha_page(
            {"aba": ["fluxo"]}, service=service)
        for trecho in ("Mensagem chega", "Gatilho do DM", "Espera",
                       "Resposta automática", "Comentários",
                       "Comentários no ATTO",
                       "comment_atto_filter",
                       "auto_trigger_type", "comment_trigger_type",
                       "auto_expire_minutes", "auto_debounce_seconds",
                       "auto_typing_delay_ms", "auto_unknown_text",
                       "auto_finish_keywords", "auto_listening_from_me",
                       "auto_stop_bot_from_me", "auto_keep_open",
                       "auto_ignore_list", "Salvar fluxo/automação"):
            self.assertIn(trecho, html)
        service.stop()


if __name__ == "__main__":
    unittest.main()
