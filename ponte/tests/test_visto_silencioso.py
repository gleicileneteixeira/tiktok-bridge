"""Visto fase 2 (silencioso): indicador escrito "Visto"/"Seen".

O TikSocket (patch 0009) devolve read=True na nossa mensagem quando
o indicador de status aparece logo depois dela, fora da bolha. A
ponte marca read uma vez nas saídas aguardando que casam, sem
inventar visto sem indicador e sem repetir PATCH. A vigia leve só
abre conversa aguardando visto e sem não-lida nossa.
"""
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

CHAT = "0:1:2:3"


def _service(extra_env=None):
    values = {"BRIDGE_LIGHT_MODE":"false","SEEN_WATCH_ENABLED":"true",
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "COMMENT_POLL_SECONDS": "300",
    }
    values.update(extra_env or {})
    config = Config(values)
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    service = BridgeService(config, Store(config.sqlite_path),
                            tiktok, chatwoot)
    service.store.save_display_map(7, "tiktok-chat-0:1:2:3")
    service.store.save_conversation(CHAT, "tiktok-chat-0:1:2:3", 7)
    return service, tiktok, chatwoot


def _pending(service, message_id=42, tiktok_id="m1", delivered_at=None):
    service.store.save_outbound_read_pending(
        CHAT, 7, message_id, source_id="tiktok-chat-0:1:2:3",
        tiktok_id=tiktok_id,
        now=delivered_at if delivered_at is not None else time.time())


def _reads(chatwoot):
    return [c for c in chatwoot.update_message_status.call_args_list
            if c[0][3] == "read"]


def _mine(mid="m1", read=True, at=None, text="Oi"):
    msg = {"id": mid, "kind": "text", "text": text,
           "from_me": True, "read": read}
    if at is not None:
        msg["at"] = at
    return msg


class TestVistoSilencioso(unittest.TestCase):
    def test_indicador_marca_read_uma_vez_sem_resposta(self):
        service, _tiktok, chatwoot = _service()
        _pending(service)
        marked = service._mark_seen_from_indicator(CHAT, [_mine()])
        self.assertEqual(marked, 1)
        reads = _reads(chatwoot)
        self.assertEqual(len(reads), 1)
        self.assertEqual(reads[0][0][:3],
                         ("tiktok-chat-0:1:2:3", 7, 42))
        # Repetir a leitura não repete o PATCH.
        self.assertEqual(
            service._mark_seen_from_indicator(CHAT, [_mine()]), 0)
        self.assertEqual(len(_reads(chatwoot)), 1)

    def test_palavra_visto_digitada_pela_pessoa_nao_marca(self):
        service, _tiktok, chatwoot = _service()
        _pending(service)
        messages = [
            _mine(read=False),
            {"id": "r1", "kind": "text", "text": "visto",
             "from_me": False, "read": False},
        ]
        self.assertEqual(
            service._mark_seen_from_indicator(CHAT, messages), 0)
        self.assertEqual(_reads(chatwoot), [])
        self.assertEqual(
            len(service.store.pending_outbound_reads(chat_id=CHAT)), 1)

    def test_sem_indicador_nao_marca(self):
        service, _tiktok, chatwoot = _service()
        _pending(service)
        self.assertEqual(
            service._mark_seen_from_indicator(
                CHAT, [_mine(read=False)]), 0)
        self.assertEqual(_reads(chatwoot), [])

    def test_indicador_acumulativo_ate_a_mensagem_vista(self):
        service, _tiktok, chatwoot = _service()
        now = time.time()
        _pending(service, 41, "m0", now - 120)
        _pending(service, 42, "m1", now - 60)
        _pending(service, 43, "m2", now)
        marked = service._mark_seen_from_indicator(
            CHAT, [_mine("m0"), _mine("m1"), _mine("m2", read=False)])
        self.assertEqual(marked, 2)
        self.assertEqual(
            [p["message_id"] for p in
             service.store.pending_outbound_reads(chat_id=CHAT)], [43])

    def test_sem_id_casando_usa_horario_da_mensagem_vista(self):
        service, _tiktok, chatwoot = _service()
        stamp = int(time.time()) - 3600
        _pending(service, 42, "outro-id", stamp + 30)
        _pending(service, 43, "outro-id-2", stamp + 3600)
        marked = service._mark_seen_from_indicator(
            CHAT, [_mine("m9", at=stamp)])
        self.assertEqual(marked, 1)
        self.assertEqual(
            [p["message_id"] for p in
             service.store.pending_outbound_reads(chat_id=CHAT)], [43])

    def test_sem_id_nem_horario_nao_inventa(self):
        service, _tiktok, chatwoot = _service()
        _pending(service, 42, "outro-id")
        self.assertEqual(
            service._mark_seen_from_indicator(CHAT, [_mine("m9")]), 0)
        self.assertEqual(_reads(chatwoot), [])

    def test_vigia_marca_so_conversa_sem_nao_lida(self):
        service, tiktok, chatwoot = _service()
        _pending(service)
        tiktok.chats.return_value = [{"id": CHAT, "unread": False}]
        tiktok.messages.return_value = [_mine()]
        self.assertEqual(service.check_seen_once(), 1)
        self.assertEqual(len(_reads(chatwoot)), 1)

    def test_vigia_nao_abre_conversa_com_nao_lida_nossa(self):
        service, tiktok, chatwoot = _service()
        _pending(service)
        tiktok.chats.return_value = [{"id": CHAT, "unread": True}]
        self.assertEqual(service.check_seen_once(), 0)
        tiktok.messages.assert_not_called()
        self.assertEqual(_reads(chatwoot), [])

    def test_vigia_desligada_nao_confere(self):
        service, tiktok, _chatwoot = _service(
            {"SEEN_WATCH_ENABLED": "false"})
        _pending(service)
        self.assertEqual(service.check_seen_once(), 0)
        tiktok.chats.assert_not_called()

    def test_patch_0009_status_fora_da_bolha(self):
        root = os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        patch = pathlib.Path(
            root, "tiksocket", "patches",
            "0009-visto-escrito.patch").read_text(encoding="utf-8")
        # Indicador só fora de bolha/botão/menu/diálogo, texto exato.
        self.assertIn("dm-new-chat-item], button", patch)
        self.assertIn("seenRe", patch)
        self.assertIn("statuses", patch)
        self.assertIn('"read": read', patch)
        dockerfile = pathlib.Path(
            root, "tiksocket", "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("0009-visto-escrito.patch", dockerfile)


if __name__ == "__main__":
    unittest.main()
