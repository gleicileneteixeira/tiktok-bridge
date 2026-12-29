"""Fluxo comentário -> DM (pedido dela, 2026-12-28).

Sem rede: comentou quero/kit, o robô abre o DM pelo @, envia, só
depois avisa no comentário e curte o comentário da pessoa e a
própria resposta. Falha do DM nunca gera "te enviei" falso.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.caixinha import render_caixinha_page  # noqa: E402
from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import TikSocketClient, TikSocketError  # noqa: E402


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
        "AUTO_MESSAGE_MIN_INTERVAL_SECONDS": "0",
    }
    values.update(overrides)
    config = Config(values)
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.login_state.return_value = {
        "state": "open", "profile": {"username": "gleicy.cnh"}}
    tiktok.chats.return_value = []
    tiktok.messages.return_value = []
    tiktok.start_chat.return_value = {
        "chat_id": "0:1:111:222", "id": "msg-1", "pending": False}
    tiktok.reply_comment.return_value = {"id": "resposta-1"}
    tiktok.like_comment.return_value = {"ok": True}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    service._comments_bootstrapped = True
    service._my_username = "gleicy.cnh"
    return service, tiktok


def _enable_dm(service, fallback="nenhum", like=True):
    return service.update_caixinha_settings(
        True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
        comment_auto_keywords="kit, quero",
        comment_auto_text="Oi, {usuario}! Me chama no WhatsApp 31 99177-7947.",
        comment_auto_mode="dm",
        comment_dm_text="Oi, {nome}! Vi seu comentário e te explico "
                        "melhor por aqui. WhatsApp 31 99177-7947.",
        comment_dm_notice_text="Oi, {usuario}! Te enviei no DM. "
                               "Qualquer coisa, WhatsApp 31 99177-7947.",
        comment_dm_fallback=fallback,
        comment_like_enabled=like)


class TestComentarioDM(unittest.TestCase):
    def test_ordem_curtida_dm_aviso_curtida_propria(self):
        service, tiktok = _service()
        _enable_dm(service)
        order = []
        tiktok.like_comment.side_effect = (
            lambda post, cid: order.append(("like", cid)) or {"ok": True})
        tiktok.start_chat.side_effect = (
            lambda user, text, client_id: order.append(("dm", user))
            or {"chat_id": "0:1:111:222", "id": "msg-1"})
        tiktok.reply_comment.side_effect = (
            lambda post, cid, text: order.append(("aviso", text))
            or {"id": "resposta-1"})
        service.handle_comment(
            {"id": "cm1", "author": "maria", "author_nickname": "Maria",
             "text": "quero o kit"}, "post1", None)
        self.assertEqual(
            [step[0] for step in order],
            ["like", "dm", "aviso", "like"])
        self.assertEqual(order[0][1], "cm1")
        self.assertEqual(order[1][1], "maria")
        self.assertIn("Te enviei no DM", order[2][1])
        self.assertIn("@maria", order[2][1])
        self.assertEqual(order[3][1], "resposta-1")
        # DM com nome e client_id estável anti-duplicação.
        args, kwargs = tiktok.start_chat.call_args
        self.assertIn("Maria", args[1])
        self.assertEqual(kwargs["client_id"], "comment-dm-cm1")
        # Nada no ATTO.
        service.chatwoot.ensure_contact.assert_not_called()
        service.chatwoot.ensure_conversation.assert_not_called()
        service.chatwoot.create_message.assert_not_called()
        service.stop()

    def test_duplicacao_pessoa_video_e_desligado(self):
        service, tiktok = _service()
        _enable_dm(service)
        comment = {"id": "cm1", "author": "maria", "text": "quero"}
        service.handle_comment(comment, "post1", None)
        service.handle_comment(comment, "post1", None)
        service.handle_comment(
            {"id": "cm2", "author": "maria", "text": "kit"},
            "post1", None)
        tiktok.start_chat.assert_called_once()
        # Desligar no painel para tudo.
        service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=False,
            comment_auto_keywords="kit", comment_auto_text="Oi",
            comment_auto_mode="dm", comment_dm_text="Oi",
            comment_dm_notice_text="Te enviei no DM")
        service.handle_comment(
            {"id": "cm3", "author": "joana", "text": "quero"},
            "post1", None)
        tiktok.start_chat.assert_called_once()
        service.stop()

    def test_falha_dm_sem_aviso_falso_padrao_seguro(self):
        service, tiktok = _service()
        _enable_dm(service, fallback="nenhum")
        tiktok.start_chat.side_effect = TikSocketError(
            403, "request_pending", "request pending")
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero o kit"},
            "post1", None)
        tiktok.reply_comment.assert_not_called()
        events = " ".join(
            str(item) for item in service.recent_lines)
        self.assertIn("NÃO foi postado", events)
        service.stop()

    def test_falha_dm_plano_b_whatsapp_sem_dizer_enviou(self):
        service, tiktok = _service()
        _enable_dm(service, fallback="comentario_whatsapp")
        tiktok.start_chat.side_effect = TikSocketError(
            502, "not_delivered", "refused")
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero"},
            "post1", None)
        tiktok.reply_comment.assert_called_once()
        reply = tiktok.reply_comment.call_args[0][2]
        self.assertIn("WhatsApp", reply)
        self.assertNotIn("Te enviei no DM", reply)
        # Curtida da pessoa + da própria resposta do plano B.
        self.assertEqual(tiktok.like_comment.call_count, 2)
        service.stop()

    def test_dm_sem_prova_nao_avisa(self):
        service, tiktok = _service()
        _enable_dm(service)
        tiktok.start_chat.return_value = {}
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "kit"},
            "post1", None)
        tiktok.reply_comment.assert_not_called()
        service.stop()

    def test_curtida_falha_nao_trava_dm_nem_aviso(self):
        service, tiktok = _service()
        _enable_dm(service)
        tiktok.like_comment.side_effect = TikSocketError(
            502, "unavailable", "like failed")
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero"},
            "post1", None)
        tiktok.start_chat.assert_called_once()
        tiktok.reply_comment.assert_called_once()
        events = " ".join(str(i) for i in service.recent_lines)
        self.assertIn("Não consegui curtir", events)
        service.stop()

    def test_curtida_desligada_na_tela(self):
        service, tiktok = _service()
        _enable_dm(service, like=False)
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero"},
            "post1", None)
        tiktok.like_comment.assert_not_called()
        tiktok.start_chat.assert_called_once()
        tiktok.reply_comment.assert_called_once()
        service.stop()

    def test_modo_antigo_intacto_sem_dm_sem_curtida(self):
        service, tiktok = _service()
        service.update_caixinha_settings(
            True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
            comment_auto_keywords="kit",
            comment_auto_text="Oi! Me chama no WhatsApp.")
        settings = service.caixinha_settings()
        self.assertEqual(settings["comment_auto_mode"], "comentario")
        # Exemplos do modo DM só exibição até salvar.
        self.assertEqual(settings["comment_dm_text"], "")
        self.assertIn("WhatsApp", settings["comment_dm_display_text"])
        self.assertIn(
            "Te enviei no DM", settings["comment_dm_notice_display_text"])
        service.handle_comment(
            {"id": "cm1", "author": "maria", "text": "quero o kit"},
            "post1", None)
        tiktok.reply_comment.assert_called_once()
        tiktok.start_chat.assert_not_called()
        tiktok.like_comment.assert_not_called()
        service.stop()

    def test_sem_arroba_nao_envia_dm(self):
        service, tiktok = _service()
        _enable_dm(service)
        service.handle_comment(
            {"id": "cm1", "author": "", "text": "quero"},
            "post1", None)
        tiktok.start_chat.assert_not_called()
        tiktok.reply_comment.assert_not_called()
        service.stop()

    def test_validacao_modo_dm(self):
        service, _ = _service()
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(
                True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
                comment_auto_keywords="kit", comment_auto_text="Oi",
                comment_auto_mode="dm", comment_dm_text="",
                comment_dm_notice_text="Te enviei no DM")
        with self.assertRaises(ValueError):
            service.update_caixinha_settings(
                True, False, "", comment_auto_enabled=True, comment_auto_period_days=0,
                comment_auto_keywords="kit", comment_auto_text="",
                comment_auto_mode="dm", comment_dm_text="Oi no DM",
                comment_dm_notice_text="Te enviei no DM",
                comment_dm_fallback="comentario_whatsapp")
        service.stop()


    def test_tela_fluxo_mostra_modo_textos_plano_b_e_curtida(self):
        service, _ = _service()
        _enable_dm(service, fallback="comentario_whatsapp")
        ui = mock.MagicMock()
        ui.chats.return_value = []
        page = render_caixinha_page({"aba": ["fluxo"]}, service, ui)
        for trecho in (
                "Responder no comentário",
                "Enviar no DM e avisar no comentário",
                "Mensagem que vai no DM da pessoa",
                "Aviso no comentário depois do DM",
                "Se o DM falhar ou for bloqueado",
                "curtir o comentário da pessoa",
                "solicitações"):
            self.assertIn(trecho, page)
        self.assertIn("value='dm' checked", page)
        service.stop()


class TestClienteStartChatLike(unittest.TestCase):
    def test_endpoints_reais_do_tiksocket(self):
        client = TikSocketClient("http://127.0.0.1:8787", "tok", "conta1")
        calls = []
        client._request = lambda method, path, payload=None, timeout=30: (
            calls.append((method, path, payload)) or {"ok": True})
        client.start_chat("@maria", "Oi", client_id="comment-dm-cm1")
        client.like_comment("post1", "cm1")
        self.assertEqual(calls[0][0:2], ("POST", "/api/accounts/conta1/chats"))
        self.assertEqual(calls[0][2]["username"], "maria")
        self.assertEqual(calls[0][2]["client_id"], "comment-dm-cm1")
        self.assertEqual(
            calls[1][0:2],
            ("POST", "/api/accounts/conta1/post/like-comment"))
        self.assertEqual(calls[1][2], {"post": "post1", "comment_id": "cm1"})


if __name__ == "__main__":
    unittest.main()
