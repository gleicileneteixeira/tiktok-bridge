"""IA só sugere, chamar no DM, combinada, macro e CPU leve. Sem rede."""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_comentarios_atto import _comment, _service  # noqa: E402
from app.caixinha import _comment_inbox_html, render_caixinha_page  # noqa: E402


class TestIaDmMacro(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok, self.chatwoot = _service()
        self.addCleanup(self.service.stop)
        self.service.store.set_state("comment_auto_keywords", "quero, kit")
        self.service.handle_comment(_comment(), "999", None)
        self.tiktok.start_chat.return_value = {"id": "dm1"}
        self.tiktok.reply_comment.return_value = {"id": "resp1"}

    def test_ia_sugere_melhora_e_nao_envia(self):
        fake = mock.MagicMock()
        fake.suggest.return_value = "Oi, Maria! Me chama no WhatsApp."
        result = self.service.suggest_comment_reply(
            "111", draft="oi chama no zap", ai_client=fake)
        self.assertTrue(result["ok"])
        self.assertTrue(result["improved_draft"])
        self.tiktok.reply_comment.assert_not_called()
        self.tiktok.start_chat.assert_not_called()
        # Sem chave/modelo: aviso simples do que falta.
        result = self.service.suggest_comment_reply("111")
        self.assertFalse(result["ok"])
        self.assertIn("Responder com IA", result["error"])

    def test_chamar_dm_sem_at_falha_e_nao_repete(self):
        # Sem registro e sem @, falha sem mandar para ninguém.
        result = self.service.call_dm_from_comment(
            comment_id="sem-registro", author="", text="oi")
        self.assertFalse(result["ok"])
        self.tiktok.start_chat.assert_not_called()
        result = self.service.call_dm_from_comment(
            comment_id="111", text="Oi, Maria!")
        self.assertTrue(result["ok"])
        self.tiktok.start_chat.assert_called_once()
        self.assertEqual(
            self.tiktok.start_chat.call_args.args[0], "maria")
        again = self.service.call_dm_from_comment(
            comment_id="111", text="Oi de novo")
        self.assertTrue(again["already_called"])
        self.assertEqual(self.tiktok.start_chat.call_count, 1)

    def test_combinada_ordem_e_sem_repetir(self):
        result = self.service.comment_combined_action(
            "999", "111", reply_text="Te chamei no DM!",
            dm_text="Oi, Maria!", author="maria")
        self.assertTrue(result["ok"], result)
        self.tiktok.reply_comment.assert_called_once()
        self.tiktok.start_chat.assert_called_once()
        self.tiktok.like_comment.assert_called_once()
        again = self.service.comment_combined_action(
            "999", "111", reply_text="de novo",
            dm_text="de novo", author="maria")
        self.assertTrue(again["ok"], again)
        self.assertEqual(self.tiktok.reply_comment.call_count, 1)
        self.assertEqual(self.tiktok.start_chat.call_count, 1)
        self.assertEqual(self.tiktok.like_comment.call_count, 1)

    def test_combinada_um_passo_falha_outros_tentam(self):
        self.tiktok.start_chat.side_effect = RuntimeError("bloqueado")
        result = self.service.comment_combined_action(
            "999", "111", reply_text="Oi!", dm_text="Oi DM",
            author="maria")
        self.assertFalse(result["ok"])
        self.assertTrue(result["steps"]["responder"]["ok"])
        self.assertFalse(result["steps"]["dm"]["ok"])
        self.assertTrue(result["steps"]["curtir"]["ok"])

    def test_curtir_idempotente_e_atto(self):
        self.service.set_comment_atto_filter("todos")
        self.service.handle_comment(_comment(id="222"), "999", None)
        display_id = self.service.store.get_comment_conversation("222")
        result = self.service.comment_action_from_atto(
            "like_comment", display_id=display_id)
        self.assertTrue(result["ok"])
        again = self.service.comment_action_from_atto(
            "like_comment", display_id=display_id)
        self.assertTrue(again["already_liked"])
        self.assertEqual(self.tiktok.like_comment.call_count, 1)

    def test_macro_nasce_desligada_e_ligada_executa_passos(self):
        settings = self.service.caixinha_settings()
        self.assertFalse(settings["comment_macro_enabled"])
        self.service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=False,
            comment_auto_keywords="quero, kit",
            comment_auto_text="Te chamei no DM, {usuario}!",
            comment_dm_text="Oi, {nome}! Vi seu comentário.",
            comment_auto_period_days=7,
            comment_macro_enabled=True, comment_macro_reply=True,
            comment_macro_dm=True, comment_macro_like=True,
            comment_macro_limit=5, comment_macro_pause_seconds=0)
        self.service.handle_comment(_comment(id="333"), "999", None)
        # DM entrou: não responde no comentário; curte nos dois casos.
        self.tiktok.reply_comment.assert_not_called()
        self.tiktok.start_chat.assert_called()
        self.tiktok.like_comment.assert_called()
        # Releitura não repete pessoa/comentário.
        counts = (self.tiktok.reply_comment.call_count,
                  self.tiktok.start_chat.call_count,
                  self.tiktok.like_comment.call_count)
        self.service.handle_comment(_comment(id="333"), "999", None)
        self.assertEqual(counts, (
            self.tiktok.reply_comment.call_count,
            self.tiktok.start_chat.call_count,
            self.tiktok.like_comment.call_count))

    def test_macro_dm_bloqueado_plano_b_comentario(self):
        self.service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=False,
            comment_auto_keywords="quero, kit",
            comment_auto_text="Me chama no WhatsApp, {usuario}!",
            comment_dm_text="Oi! Me chama no WhatsApp.",
            comment_auto_period_days=7,
            comment_macro_enabled=True, comment_macro_reply=True,
            comment_macro_dm=True, comment_macro_like=True,
            comment_macro_limit=5, comment_macro_pause_seconds=0)
        self.tiktok.start_chat.side_effect = RuntimeError("bloqueado")
        self.service.handle_comment(_comment(id="444"), "999", None)
        self.tiktok.like_comment.assert_called()
        self.tiktok.reply_comment.assert_called_once()
        # Releitura não repete plano B nem curtida.
        self.service.handle_comment(_comment(id="444"), "999", None)
        self.assertEqual(self.tiktok.reply_comment.call_count, 1)

    def test_macro_sem_periodo_nao_liga(self):
        with self.assertRaises(ValueError):
            self.service.update_caixinha_settings(
                True, False, "", comment_auto_enabled=False,
                comment_auto_keywords="quero",
                comment_auto_text="Oi!",
                comment_dm_text="Oi DM",
                comment_macro_enabled=True)

    def test_tela_botoes_e_macro(self):
        data = self.service.comment_panel_data()
        html = _comment_inbox_html(data)
        self.assertIn("Responder com IA", html)
        self.assertIn("Chamar no DM", html)
        self.assertIn("Responder + chamar no DM + curtir", html)
        page = render_caixinha_page(
            {"aba": ["fluxo"]}, self.service)
        self.assertIn("Macro: responder + chamar no DM + curtir", page)
        self.assertIn("comment_macro_enabled", page)

    def test_adaptador_api_oficial_falha_visivel(self):
        from app.comment_actions import (
            CommentActionUnavailable, make_comment_actions)
        api = make_comment_actions("api_official", self.tiktok)
        with self.assertRaises(CommentActionUnavailable):
            api.reply_comment("999", "111", "oi")
        with self.assertRaises(CommentActionUnavailable):
            api.start_chat("maria", "oi", client_id="x")
        robo = make_comment_actions("robo", self.tiktok)
        robo.like_comment("999", "111")
        self.tiktok.like_comment.assert_called()
        # Trocar a fonte no painel não refaz fluxo: macro com API
        # falha visível e volta para robô pela mesma escolha.
        self.service.store.set_state(
            "comment_action_source", "api_official")
        result = self.service.like_comment_manual("999", "555")
        self.assertFalse(result["ok"])
        self.assertIn("API oficial ainda não conectada",
                      result["error"])
        self.service.store.set_state("comment_action_source", "robo")
        self.assertEqual(
            self.service.caixinha_settings()["comment_action_source"],
            "robo")

    def test_cpu_patch_e_limites(self):
        root = os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        patch = open(os.path.join(
            root, "tiksocket", "patches",
            "0013-cpu-leve-sem-midia.patch"), encoding="utf-8").read()
        self.assertIn("autoplay-policy", patch)
        self.assertIn("animation-play-state:paused", patch)
        dockerfile = open(os.path.join(
            root, "tiksocket", "Dockerfile"), encoding="utf-8").read()
        self.assertIn("0013-cpu-leve-sem-midia.patch", dockerfile)
        compose = open(os.path.join(
            root, "instalador", "windows", "docker-compose.yml"),
            encoding="utf-8").read()
        self.assertIn('cpus: "0.75"', compose)
        self.assertIn("mem_limit: 1536m", compose)


if __name__ == "__main__":
    unittest.main()
