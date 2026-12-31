"""Pacote que a IA local disse ter feito e não estava no Git.

Recuperação offline (PC desligado à noite), detecção por prévia
mudada, reenvio automático seguro, comentários pela notificação e
solicitações 501 sem fingir aceito. Sem rede.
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
from app.tiksocket_client import TikSocketError  # noqa: E402

CHAT = {"id": "0:1:111:222", "name": "Maria", "unread": True,
        "preview": "quero o kit", "date": "ontem"}


def _service(data_dir=None, last_online=None):
    data_dir = data_dir or tempfile.mkdtemp()
    config = Config({"BRIDGE_LIGHT_MODE":"false","ACCEPT_MESSAGE_REQUESTS":"true","SEEN_WATCH_ENABLED":"true",
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": data_dir,
        "AUTO_MESSAGE_ENABLED": "false",
    })
    store = Store(config.sqlite_path)
    if last_online is not None:
        store.set_state("last_online_at", str(last_online))
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    chatwoot.ensure_conversation.return_value = 10
    chatwoot.create_message.return_value = {"id": 99}
    service = BridgeService(config, store, tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    service._requests_pause_seconds = 0
    return service, tiktok, chatwoot, config


def _msg(mid, text, at):
    return {"id": mid, "kind": "text", "text": text,
            "from_me": False, "at": at}


def _texts(chatwoot):
    return [c.args[2] for c in chatwoot.create_message.call_args_list]


def _payload(mid=42):
    return {
        "event": "message_created", "message_type": "outgoing",
        "private": False, "id": mid, "content": "Oi, tudo bem?",
        "conversation": {"id": 7, "custom_attributes": {
            "tiktok_tipo": "dm", "tiktok_chat_id": CHAT["id"]}},
    }


class TestRecuperaOffline(unittest.TestCase):
    def test_pc_off_mais_de_24h_mensagem_entra(self):
        agora = time.time()
        # Último sinal de vida há 2 dias; mensagem chegou há 36 h,
        # com o PC desligado. Sem recuperação, a regra das 24 h
        # seguraria como antiga.
        service, tiktok, chatwoot, _ = _service(
            last_online=agora - 2 * 24 * 3600)
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [
            _msg("n1", "quero o kit", agora - 36 * 3600)]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["quero o kit"])
        # Replay não duplica.
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["quero o kit"])

    def test_anterior_ao_last_online_continua_segurada(self):
        agora = time.time()
        service, tiktok, chatwoot, _ = _service(
            last_online=agora - 2 * 24 * 3600)
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [
            _msg("a1", "mensagem de antes de desligar",
                 agora - 3 * 24 * 3600),
            _msg("n1", "chegou com o PC desligado",
                 agora - 36 * 3600),
        ]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot),
                         ["chegou com o PC desligado"])

    def test_teto_de_7_dias(self):
        agora = time.time()
        # Fora há 30 dias: recuperação só alcança 7 dias para trás.
        service, tiktok, chatwoot, _ = _service(
            last_online=agora - 30 * 24 * 3600)
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [
            _msg("a1", "de 10 dias atrás", agora - 10 * 24 * 3600),
            _msg("n1", "de 3 dias atrás", agora - 3 * 24 * 3600),
        ]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["de 3 dias atrás"])

    def test_previa_mudada_detecta_mesmo_lida_no_celular(self):
        agora = time.time()
        service, tiktok, chatwoot, _ = _service()
        chat = dict(CHAT, unread=False, preview="oi", date="10:00")
        tiktok.chats.return_value = [chat]
        tiktok.messages.return_value = [_msg("m1", "oi", agora - 3600)]
        service.resync(force=True)
        # Primeira leitura sem unread só guarda a assinatura.
        self.assertEqual(_texts(chatwoot), [])
        # Ela leu no celular (unread continua False), mas a prévia
        # mudou: mensagem nova tem que ser buscada.
        chat2 = dict(chat, preview="quero o kit", date="10:05")
        tiktok.chats.return_value = [chat2]
        tiktok.messages.return_value = [
            _msg("m1", "oi", agora - 3600),
            _msg("m2", "quero o kit", agora - 60),
        ]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["quero o kit"])

    def test_sinal_de_vida_guardado_no_banquinho(self):
        service, tiktok, _cw, _ = _service()
        service._touch_online(force=True)
        self.assertGreater(service._last_online_at(), 0)


class TestReenvioSeguro(unittest.TestCase):
    def test_502_entra_na_fila_e_reenvio_entrega(self):
        service, tiktok, chatwoot, _ = _service()
        service.store.save_display_map(7, "tiktok-user-x")
        tiktok.send_message.side_effect = TikSocketError(
            502, "unavailable", "x")
        service.handle_outbound(_payload())
        fila = service.store.get_send_retry("chatwoot-42")
        self.assertIsNotNone(fila)
        self.assertEqual(fila["state"], "pending")
        # Rodada da fila: agora o TikTok aceita, mesmo client_id.
        tiktok.send_message.side_effect = None
        tiktok.send_message.return_value = {"id": "srv1"}
        done = service.process_send_retries_once(
            now=fila["next_retry_at"] + 1)
        self.assertEqual(done, 1)
        self.assertIsNone(service.store.get_send_retry("chatwoot-42"))
        ids = [c.kwargs["client_id"]
               for c in tiktok.send_message.call_args_list]
        self.assertTrue(all(i == "chatwoot-42" for i in ids))
        status = [c.args[3] for c in
                  chatwoot.update_message_status.call_args_list]
        self.assertEqual(status[-1], "delivered")

    def test_timeout_incerto_nunca_entra_na_fila(self):
        service, tiktok, _cw, _ = _service()
        service._echo_confirm_wait = 0.01
        tiktok.send_message.side_effect = TikSocketError(
            0, "timeout", "incerto")
        service.handle_outbound(_payload())
        self.assertIsNone(service.store.get_send_retry("chatwoot-42"))
        self.assertEqual(tiktok.send_message.call_count, 1)

    def test_fila_persiste_e_esgota_com_falha_visivel(self):
        data_dir = tempfile.mkdtemp()
        service, tiktok, chatwoot, _ = _service(data_dir)
        service.store.save_display_map(7, "tiktok-user-x")
        tiktok.send_message.side_effect = TikSocketError(
            503, "unavailable", "x")
        service.handle_outbound(_payload())
        # Reinício: fila continua no banquinho.
        service2, tiktok2, chatwoot2, _ = _service(data_dir)
        service2.store.save_display_map(7, "tiktok-user-x")
        fila = service2.store.get_send_retry("chatwoot-42")
        self.assertIsNotNone(fila)
        tiktok2.send_message.side_effect = TikSocketError(
            503, "unavailable", "x")
        now = fila["next_retry_at"] + 1
        for _ in range(service2._send_retry_max_rounds):
            service2.process_send_retries_once(now=now)
            fila = service2.store.get_send_retry("chatwoot-42")
            now = fila["next_retry_at"] + 1
        self.assertEqual(fila["state"], "failed")
        avisos = [c.args[2] for c in
                  chatwoot2.create_message.call_args_list]
        self.assertTrue(any("mesmo tentando de novo" in a
                            for a in avisos))


class TestComentarioNotificacaoESolicitacao(unittest.TestCase):
    def test_post_comments_vazio_registra_pela_notificacao(self):
        service, tiktok, _cw, _ = _service()
        service._my_username = "gleicy.cnh"
        agora = int(time.time())
        tiktok.notifications.return_value = [{
            "id": "n1", "kind": "comment", "users": ["maria"],
            "text": "quero o kit", "created": agora - 3600,
            "post_id": "v1", "comment_id": "c1",
        }]
        tiktok.user_posts.return_value = [
            {"id": "v1", "comments": 3, "caption": "vídeo"}]
        tiktok.post_comments.return_value = []
        status = service.refresh_comments_now()
        record = service.store.get_comment_inbox("c1")
        self.assertIsNotNone(record)
        self.assertEqual(record["state"], "aguardando")
        self.assertEqual(record["author"], "maria")
        self.assertEqual(status["comments_from_notifications"], 1)

    def test_notificacao_sem_id_nao_responde_sozinho(self):
        service, tiktok, _cw, _ = _service()
        service._my_username = "gleicy.cnh"
        service.update_caixinha_settings(
            True, False, "", trigger_options={
                "comment_auto_enabled": True,
                "comment_auto_period_days": 30,
                "comment_auto_keywords": ["quero"],
                "comment_auto_text": "me chama no WhatsApp",
            })
        agora = int(time.time())
        tiktok.notifications.return_value = [{
            "id": "n9", "kind": "comment", "users": ["maria"],
            "text": "quero", "created": agora - 60, "post_id": "v1",
        }]
        tiktok.user_posts.return_value = [{"id": "v1", "comments": 1}]
        tiktok.post_comments.return_value = []
        service.refresh_comments_now()
        record = service.store.get_comment_inbox("notice:n9")
        self.assertIsNotNone(record)
        self.assertEqual(record["state"], "aguardando")
        tiktok.reply_comment.assert_not_called()

    def test_solicitacoes_501_avisa_sem_fingir_aceito(self):
        service, tiktok, _cw, _ = _service()
        tiktok.message_requests.side_effect = TikSocketError(
            501, "not_supported", "no message requests entry")
        self.assertEqual(service.accept_message_requests_once(), 0)
        aviso = service.caixinha_settings()["requests_unavailable"]
        self.assertIn("não está disponível", aviso)
        events = [e["event"] for e in service.guard.events]
        self.assertIn("solicitacoes_indisponivel", events)
        # Descansa: não martela de novo na rodada seguinte.
        service.accept_message_requests_once()
        self.assertEqual(tiktok.message_requests.call_count, 1)

    def test_patch_0010_refresh_e_comment_id(self):
        root = os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        patch = open(os.path.join(
            root, "tiksocket/patches/"
            "0010-refresh-inbox-e-notificacao-comentario.patch")).read()
        self.assertIn("INBOX_REFRESH_SECONDS = 50.0", patch)
        self.assertIn("SEND_PRIORITY._senders == 0", patch)
        self.assertIn("comment_id", patch)
        dockerfile = open(os.path.join(
            root, "tiksocket/Dockerfile")).read()
        self.assertIn(
            "0010-refresh-inbox-e-notificacao-comentario.patch",
            dockerfile)
        self.assertLess(
            dockerfile.index("0009-visto-escrito.patch"),
            dockerfile.index("0010-refresh-inbox"))


if __name__ == "__main__":
    unittest.main()
