"""Ordem e mensagem antiga como hoje (caso Gleice 2026-12-28 23:24).

Conversa #1338: recebidas antigas ("Desculpa estava ocupada /
Preciso passar no teórico / Tem como me ajudar") carimbadas com a
hora da entrega (22:02) e ela respondeu achando que era de hoje.
Regra dela (23:25): ver a data/hora da última mensagem conhecida e
só entregar como nova a próxima DEPOIS dela; anterior/igual é
histórico. Sem horário confiável, não é nova só por aparecer agora.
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

CHAT = {"id": "0:1:111:222", "name": "Ivoneide", "unread": True}


def _service(data_dir=None):
    config = Config({"BRIDGE_LIGHT_MODE":"false","ACCEPT_MESSAGE_REQUESTS":"true","SEEN_WATCH_ENABLED":"true",
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": data_dir or tempfile.mkdtemp(),
        "AUTO_MESSAGE_ENABLED": "false",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    chatwoot.ensure_conversation.return_value = 1338
    chatwoot.create_message.return_value = {"id": 99}
    service = BridgeService(config, Store(config.sqlite_path),
                            tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot, config


def _msg(mid, text, at=None, from_me=False):
    msg = {"id": mid, "kind": "text", "text": text, "from_me": from_me}
    if at is not None:
        msg["at"] = at
    return msg


def _texts(chatwoot):
    return [c.args[2] for c in chatwoot.create_message.call_args_list]


class TestAntigaComoHoje(unittest.TestCase):
    def test_mes_passado_chegando_hoje_nao_entra_nova_entra(self):
        service, tiktok, chatwoot, _c = _service()
        agora = time.time()
        mes_passado = agora - 30 * 24 * 3600
        antigas = [
            _msg("a1", "Desculpa estava ocupada", mes_passado),
            _msg("a2", "Preciso passar no teórico", mes_passado + 60),
            _msg("a3", "Tem como me ajudar", mes_passado + 120),
        ]
        nova = _msg("n1", "Mas ok obrigada", agora - 60)
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = antigas + [nova]
        service.resync(force=True)
        # Só a de hoje entra; as de mês passado não viram "hoje".
        self.assertEqual(_texts(chatwoot), ["Mas ok obrigada"])
        events = [e["event"] for e in service.guard.events]
        self.assertIn("historico_antigo_segurado", events)
        # Replay de novo: nada duplica, antiga continua fora.
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["Mas ok obrigada"])

    def test_antiga_sozinha_nao_dispara_automatica(self):
        service, tiktok, chatwoot, _c = _service()
        service.update_caixinha_settings(
            True, True, "Oi, me chama no WhatsApp 31 99177-7947")
        antiga = _msg("a1", "Preciso passar no teórico",
                      time.time() - 30 * 24 * 3600)
        self.assertFalse(service.handle_dm_message(CHAT, antiga))
        self.assertEqual(chatwoot.create_message.call_count, 0)
        self.assertEqual(service._auto_timers, {})

    def test_fronteira_so_depois_da_ultima_conhecida(self):
        service, tiktok, chatwoot, _c = _service()
        agora = int(time.time() // 60 * 60)
        conhecida = _msg("k1", "oi de hoje", agora - 3600)
        self.assertTrue(service.handle_dm_message(CHAT, conhecida))
        # Anterior à fronteira (mesmo sendo de hoje): histórico.
        anterior = _msg("a1", "mensagem de antes", agora - 7200)
        self.assertFalse(service.handle_dm_message(CHAT, anterior))
        # Posterior à fronteira: nova, entra.
        posterior = _msg("n1", "mensagem de depois", agora - 60)
        self.assertTrue(service.handle_dm_message(CHAT, posterior))
        self.assertEqual(_texts(chatwoot),
                         ["oi de hoje", "mensagem de depois"])

    def test_sem_horario_no_resync_nao_vira_nova(self):
        service, tiktok, chatwoot, _c = _service()
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [_msg("s1", "sem horário")]
        service.resync(force=True)
        self.assertEqual(chatwoot.create_message.call_count, 0)
        events = [e["event"] for e in service.guard.events]
        self.assertIn("historico_sem_horario_segurado", events)
        # Leitura futura COM horário entrega (não ficou barrada).
        tiktok.messages.return_value = [
            _msg("s1", "sem horário", time.time() - 60)]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["sem horário"])

    def test_fora_de_ordem_entrega_na_ordem_original(self):
        service, tiktok, chatwoot, _c = _service()
        agora = time.time()
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [
            _msg("n2", "segunda", agora - 60),
            _msg("n1", "primeira", agora - 120),
            _msg("n3", "terceira", agora - 30),
        ]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot),
                         ["primeira", "segunda", "terceira"])

    def test_eco_from_me_nao_duplica_saida(self):
        service, tiktok, chatwoot, _c = _service()
        agora = time.time()
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [
            _msg("e1", "material/link/grupo", agora - 120, from_me=True),
            _msg("n1", "Não consigo receber nem imagem nem áudio",
                 agora - 60),
        ]
        service.resync(force=True)
        self.assertEqual(
            _texts(chatwoot),
            ["Não consigo receber nem imagem nem áudio"])

    def test_repeticao_legitima_depois_da_ancora_entra(self):
        service, tiktok, chatwoot, _c = _service()
        agora = int(time.time() // 60 * 60)
        primeira = _msg("k1", "oi", agora - 3600)
        self.assertTrue(service.handle_dm_message(CHAT, primeira))
        # Mesmo texto, mesmo minuto da fronteira, posição depois da
        # âncora no resync: é mensagem nova legítima.
        repetida = _msg("n1", "oi", agora - 3600)
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [primeira, repetida]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["oi", "oi"])

    def test_solicitacao_antiga_aceita_nao_despeja_historico(self):
        service, tiktok, chatwoot, _c = _service()
        service._requests_pause_seconds = 0
        agora = time.time()
        tiktok.message_requests.side_effect = [[dict(CHAT)], []]
        tiktok.chats.return_value = []
        tiktok.messages.return_value = [
            _msg("a1", "Preciso passar no teórico",
                 agora - 30 * 24 * 3600),
            _msg("n1", "quero o kit", agora - 60),
        ]
        self.assertEqual(service.accept_message_requests_once(), 1)
        self.assertEqual(_texts(chatwoot), ["quero o kit"])

    def test_webhook_saida_replay_apos_reinicio_nao_reenvia(self):
        data_dir = tempfile.mkdtemp()
        service, tiktok, chatwoot, config = _service(data_dir)
        payload = {
            "event": "message_created", "message_type": "outgoing",
            "private": False, "id": 4242, "content": "oi, tudo bem?",
            "conversation": {"id": 1338, "custom_attributes": {
                "tiktok_tipo": "dm", "tiktok_chat_id": CHAT["id"]}},
        }
        tiktok.send_message.return_value = {"id": "srv1"}
        service.handle_outbound(payload)
        sends = tiktok.send_message.call_count
        self.assertGreaterEqual(sends, 1)
        # Reinício: nova instância, mesmo banquinho, mesmo webhook.
        service2, tiktok2, _cw2, _c2 = _service(data_dir)
        service2.handle_outbound(payload)
        self.assertEqual(tiktok2.send_message.call_count, 0)

    def test_painel_mostra_hora_original_e_ordena(self):
        from app.caixinha import LocalUI, _msg_time_html, _sort_messages
        agora = time.time()
        msgs = [_msg("n2", "segunda", agora - 60),
                _msg("n1", "primeira", agora - 120)]
        self.assertEqual([m["text"] for m in _sort_messages(msgs)],
                         ["primeira", "segunda"])
        self.assertIn("msg-time", _msg_time_html(msgs[0]))
        antiga = _msg("a1", "velha", agora - 30 * 24 * 3600)
        self.assertRegex(_msg_time_html(antiga), r"\d{2}/\d{2} \d{2}:\d{2}")
        client = mock.MagicMock()
        client.messages.return_value = msgs
        ui = LocalUI(client)
        self.assertEqual(
            [m["text"] for m in ui.messages(CHAT["id"])],
            ["primeira", "segunda"])


if __name__ == "__main__":
    unittest.main()
