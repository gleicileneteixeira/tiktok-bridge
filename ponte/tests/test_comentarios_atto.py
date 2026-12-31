"""Comentários no ATTO com filtro dela, conversa separada e leve.

Escolha separada da automática: não enviar/todos/palavra-chave/
aguardando, sem padrão escondido. Resposta no ATTO volta como
resposta ao comentário; sem id real, falha visível e nunca vira DM.
Sem rede.
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.caixinha import _comment_inbox_html, render_caixinha_page  # noqa: E402
from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.studio_comments.return_value = []
    tiktok.notifications.return_value = []
    chatwoot.create_conversation.side_effect = (
        lambda source, attrs=None: {"id": 900 + chatwoot.create_conversation.call_count})
    chatwoot.create_message.return_value = {"id": 7001}
    service = BridgeService(
        config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    # Fronteira antiga: comentário de agora é novo.
    service.store.set_state("comments_frontier_at", str(time.time() - 3600))
    service._comments_bootstrapped = True
    service.store.set_state("comments_bootstrapped", "1")
    return service, tiktok, chatwoot


def _comment(**over):
    row = {
        "id": "111", "author": "maria", "author_nickname": "Maria",
        "avatar_url": "https://exemplo/foto.jpg",
        "text": "quero o kit", "created": int(time.time()),
    }
    row.update(over)
    return row


class TestComentariosAtto(unittest.TestCase):
    def setUp(self):
        self.service, self.tiktok, self.chatwoot = _service()
        self.addCleanup(self.service.stop)
        self.service.store.set_state(
            "comment_auto_keywords", "quero, kit")

    def _handle(self, comment=None, post_id="999"):
        return self.service.handle_comment(
            comment or _comment(), post_id,
            "https://www.tiktok.com/@gleicy.cnh/video/999",
            caption="Aula teórica")

    def test_sem_escolha_e_nao_enviar_nao_vai_ao_atto(self):
        self.assertIsNone(
            self.service.caixinha_settings()["comment_atto_filter"])
        self._handle()
        self.chatwoot.create_conversation.assert_not_called()
        self.service.set_comment_atto_filter("nao_enviar")
        self._handle(_comment(id="112"))
        self.chatwoot.create_conversation.assert_not_called()

    def test_todos_conversa_separada_identificada_sem_duplicar(self):
        self.service.set_comment_atto_filter("todos")
        self._handle(_comment(text="oi, gostei do vídeo"))
        self.chatwoot.ensure_contact.assert_called_once()
        args, kwargs = self.chatwoot.ensure_contact.call_args
        self.assertEqual(args[0], "tiktok-user-maria")
        self.assertEqual(args[1], "Maria")
        self.assertEqual(kwargs["avatar_url"],
                         "https://exemplo/foto.jpg")
        self.assertEqual(
            kwargs["custom_attributes"]["tiktok_username"], "maria")
        conv_args = self.chatwoot.create_conversation.call_args
        attrs = conv_args.args[1]
        self.assertEqual(attrs["tiktok_kind"], "comment")
        self.assertEqual(attrs["tiktok_tipo"], "comentario")
        self.assertEqual(attrs["tiktok_username"], "maria")
        self.assertEqual(attrs["tiktok_comment_id"], "111")
        self.assertEqual(attrs["tiktok_post_id"], "999")
        self.assertEqual(
            attrs["tiktok_studio_comments_url"],
            "https://www.tiktok.com/tiktokstudio/comment")
        self.assertIn("tiktok_open_url", attrs)
        message = self.chatwoot.create_message.call_args.args[2]
        self.assertIn("💬 Comentário no TikTok", message)
        self.assertIn("@maria", message)
        self.assertIn("oi, gostei do vídeo", message)
        self.assertIn("Aula teórica", message)
        # Releitura do mesmo comentário não duplica conversa/mensagem.
        self._handle(_comment(text="oi, gostei do vídeo"))
        self.assertEqual(self.chatwoot.create_conversation.call_count, 1)
        self.assertEqual(self.chatwoot.create_message.call_count, 1)

    def test_palavra_chave_e_aguardando_filtram(self):
        self.service.set_comment_atto_filter("palavra_chave")
        self._handle(_comment(id="201", text="oi, gostei"))
        self.chatwoot.create_conversation.assert_not_called()
        self._handle(_comment(id="202", text="quero saber"))
        self.assertEqual(self.chatwoot.create_conversation.call_count, 1)

        service, _tiktok, chatwoot = _service()
        self.addCleanup(service.stop)
        service.store.set_state("comment_auto_keywords", "quero, kit")
        service.set_comment_atto_filter("aguardando")
        service.handle_comment(
            _comment(id="301", text="oi, gostei"), "999", None)
        chatwoot.create_conversation.assert_not_called()
        service.handle_comment(
            _comment(id="302", text="quero o kit"), "999", None)
        self.assertEqual(chatwoot.create_conversation.call_count, 1)

    def test_backlog_so_dentro_periodo_e_antigo_respondido_fora(self):
        self.service.set_comment_atto_filter("todos")
        old = int(time.time() - 2 * 86400)
        # Backlog sem período escolhido: não despeja histórico.
        self._handle(_comment(id="401", created=old))
        self.chatwoot.create_conversation.assert_not_called()
        # Período 7 dias: backlog recente entra ao salvar o filtro.
        self.service.store.set_state("comment_auto_period_days", "7")
        self.service.set_comment_atto_filter("todos")
        self.assertEqual(self.chatwoot.create_conversation.call_count, 1)
        # Antigo demais e já respondido nunca entram.
        self._handle(_comment(
            id="402", created=int(time.time() - 40 * 86400)))
        self.service.store.set_state(
            "comment_auto_replied:403", str(time.time()))
        self._handle(_comment(id="403"))
        self.assertEqual(self.chatwoot.create_conversation.call_count, 1)

    def test_resposta_atto_vira_resposta_comentario(self):
        self.service.set_comment_atto_filter("todos")
        self._handle()
        display_id = self.service.store.get_comment_conversation("111")
        self.service.handle_outbound({
            "event": "message_created", "message_type": "outgoing",
            "private": False, "id": 555, "content": "Oi, Maria!",
            "conversation": {"id": display_id, "custom_attributes": {
                "tiktok_kind": "comment",
                "tiktok_comment_id": "111",
                "tiktok_post_id": "999",
            }},
        })
        self.tiktok.reply_comment.assert_called_once_with(
            "999", "111", "Oi, Maria!")
        self.tiktok.send_message.assert_not_called()
        self.assertEqual(
            self.service.store.get_comment_inbox("111")["state"],
            "respondido")
        statuses = [c.args[3] for c in
                    self.chatwoot.update_message_status.call_args_list]
        self.assertIn("delivered", statuses)
        # Segunda resposta não repete.
        self.service.handle_outbound({
            "event": "message_created", "message_type": "outgoing",
            "private": False, "id": 556, "content": "De novo",
            "conversation": {"id": display_id, "custom_attributes": {
                "tiktok_kind": "comment",
                "tiktok_comment_id": "111",
                "tiktok_post_id": "999",
            }},
        })
        self.assertEqual(self.tiktok.reply_comment.call_count, 1)

    def test_sem_id_real_aparece_e_resposta_falha_visivel(self):
        self.service.set_comment_atto_filter("todos")
        comment = _comment(id="studio-sem-id:abc", _without_reply_id=True)
        self.service.handle_comment(comment, "", None)
        self.assertEqual(self.chatwoot.create_conversation.call_count, 1)
        display_id = self.service.store.get_comment_conversation(
            "studio-sem-id:abc")
        self.service.handle_outbound({
            "event": "message_created", "message_type": "outgoing",
            "private": False, "id": 557, "content": "Oi!",
            "conversation": {"id": display_id, "custom_attributes": {
                "tiktok_kind": "comment",
                "tiktok_comment_id": "studio-sem-id:abc",
                "tiktok_post_id": "",
            }},
        })
        self.tiktok.reply_comment.assert_not_called()
        self.tiktok.send_message.assert_not_called()
        statuses = [c.args[3] for c in
                    self.chatwoot.update_message_status.call_args_list]
        self.assertIn("failed", statuses)
        avisos = [c.args[2] for c in
                  self.chatwoot.create_message.call_args_list]
        self.assertTrue(any("sem o identificador real" in a
                            for a in avisos))

    def test_painel_mostra_escolha_sem_padrao_e_leveza(self):
        data = self.service.comment_panel_data()
        html = _comment_inbox_html(data)
        self.assertIn("Comentários no ATTO", html)
        self.assertIn("ainda não escolhido", html)
        for value in ("nao_enviar", "todos", "palavra_chave",
                      "aguardando"):
            self.assertIn(f"value='{value}'", html)
        self.assertNotIn("value='todos' checked", html)
        page = render_caixinha_page(
            {"aba": ["fluxo"]}, service=self.service)
        self.assertIn("Comentários no ATTO", page)
        self.assertIn("name='comment_atto_filter'", page)
        # Leveza intacta: Studio uma página, teto 20, poll espaçado.
        self.assertEqual(self.service.COMMENT_STUDIO_COUNT, 20)
        self.assertEqual(self.service.COMMENT_SCAN_MAX_POSTS, 0)
        self.assertGreaterEqual(
            self.service.config.comment_poll_seconds, 3600)


if __name__ == "__main__":
    unittest.main()
