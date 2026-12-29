"""Mensagem antiga reaparecendo entre as novas no resync.

Caso relatado em 2026-12-26: DM nova chegou com o navegador fechado,
mas uma mensagem de dias atrás (do início da conversa, já no ATTO)
reapareceu entre as novas. O resync relê a conversa inteira e
entregava qualquer mensagem que o registro local não conhecesse
(outra ponte/versão entregou, base nova ou id instável).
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


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "AUTO_MESSAGE_ENABLED": "false",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    chatwoot.ensure_conversation.return_value = 7
    chatwoot.create_message.return_value = {"id": 99}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot


CHAT = {"id": "0:1:111:222", "name": "Maria", "unread": 1}
ANTIGA = {"id": "velha1", "kind": "text", "from_me": False,
          "text": "queria uma ajudinha sua seria possível?"}


def _texts(chatwoot):
    return [c.args[2] for c in chatwoot.create_message.call_args_list]


class TestReplayMensagemAntiga(unittest.TestCase):
    def test_antiga_desconhecida_antes_da_ancora_nao_reaparece(self):
        service, tiktok, chatwoot = _service()
        nova = {"id": "n1", "kind": "text", "text": "Oi", "from_me": False}
        # DM nova chegou ao vivo (navegador fechado): vira a âncora.
        self.assertTrue(service.handle_dm_message(CHAT, nova))
        # Resync relê a conversa inteira: antiga desconhecida antes da
        # âncora é histórico; a seguinte, depois da âncora, é nova.
        outra = {"id": "n2", "kind": "text", "text": "tudo bem?",
                 "from_me": False}
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [dict(ANTIGA), dict(nova), outra]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["Oi", "tudo bem?"])
        # Antiga ficou registrada: replay seguinte não entrega nada.
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["Oi", "tudo bem?"])
        service.stop()

    def test_sem_ancora_so_cauda_nao_lida_entra(self):
        service, tiktok, chatwoot = _service()
        agora = time.time()
        history = [
            dict(ANTIGA, at=agora - 30 * 24 * 3600),
            {"id": "v2", "kind": "text", "text": "obrigada",
             "from_me": False, "at": agora - 3600},
            {"id": "n1", "kind": "text", "text": "Oi", "from_me": False,
             "at": agora - 120},
            {"id": "n2", "kind": "text", "text": "tudo bem?",
             "from_me": False, "at": agora - 60},
        ]
        tiktok.chats.return_value = [dict(CHAT, unread=2)]
        tiktok.messages.return_value = history
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["Oi", "tudo bem?"])
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["Oi", "tudo bem?"])
        service.stop()

    def test_repeticao_legitima_depois_da_ancora_entra(self):
        service, tiktok, chatwoot = _service()
        antiga = {"id": "v1", "kind": "text", "text": "Oi",
                  "from_me": False}
        ancora = {"id": "n1", "kind": "text", "text": "quero saber",
                  "from_me": False}
        self.assertTrue(service.handle_dm_message(CHAT, ancora))
        # "Oi" de novo depois da âncora, id novo: mensagem legítima,
        # não pode ser barrada pelo fingerprint da antiga.
        repetida = {"id": "n2", "kind": "text", "text": "Oi",
                    "from_me": False}
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [antiga, ancora, repetida]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["quero saber", "Oi"])
        service.stop()

    def test_horario_em_formatos_diferentes_mesmo_fingerprint(self):
        service, _, chatwoot = _service()
        base = int(time.time()) - 3600
        from datetime import datetime, timezone
        iso = datetime.fromtimestamp(base, timezone.utc).isoformat()
        msg = {"id": "m1", "kind": "text", "text": "Oi", "from_me": False,
               "timestamp": base * 1000}  # ms
        self.assertTrue(service.handle_dm_message(CHAT, msg))
        # Replay com id instável e o mesmo instante em segundos/ISO.
        for stamp in (base, iso):
            replay = {"id": "m999", "kind": "text", "text": "Oi",
                      "from_me": False, "timestamp": stamp}
            self.assertFalse(
                service.handle_dm_message(CHAT, replay, source="resync"))
        self.assertEqual(chatwoot.create_message.call_count, 1)
        # Mesmo texto em outro instante é mensagem nova: entrega.
        nova = {"id": "m1000", "kind": "text", "text": "Oi",
                "from_me": False, "timestamp": base + 1800}
        self.assertTrue(
            service.handle_dm_message(CHAT, nova, source="resync"))
        self.assertEqual(chatwoot.create_message.call_count, 2)
        service.stop()

    def test_fingerprint_legado_gravado_continua_barrando(self):
        service, _, chatwoot = _service()
        msg = {"id": "m1", "kind": "text", "text": "Oi", "from_me": False,
               "timestamp": 1766750000000}
        # Base antiga: só o fingerprint com horário cru (ms) gravado.
        legacy = BridgeService._dm_fingerprint(
            CHAT["id"], msg, stamp="1766750000000")
        service.store.mark_delivered("dm", legacy, 1)
        replay = dict(msg, id="m999")
        self.assertFalse(
            service.handle_dm_message(CHAT, replay, source="resync"))
        chatwoot.create_message.assert_not_called()
        service.stop()


if __name__ == "__main__":
    unittest.main()


class TestBanquinhoSqliteParaSempre(unittest.TestCase):
    """Decisão dela: SQLite interno, IDs para sempre, sem Postgres."""

    def test_historico_permanente_atravessa_reinicio_e_falha(self):
        service, tiktok, chatwoot = _service()
        agora = time.time()
        nova = {"id": "n1", "kind": "text", "text": "Oi", "from_me": False,
                "at": agora - 60}
        self.assertTrue(service.handle_dm_message(CHAT, nova))
        tiktok.chats.return_value = [dict(CHAT)]
        tiktok.messages.return_value = [
            dict(ANTIGA, at=agora - 30 * 24 * 3600), dict(nova)]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["Oi"])
        # Falha de entrega repetindo o fingerprint do histórico não
        # apaga o registro permanente.
        service.store.release_delivered(
            "dm", ["velha1"] + service._dm_fingerprints(CHAT["id"], ANTIGA))
        self.assertTrue(service.store.was_delivered("dm", "velha1"))
        # Reinício (reabre o mesmo bridge.db): continua conhecido,
        # mesmo com o registro datado de anos atrás.
        path = service.config.sqlite_path
        service.store._conn.execute(
            "UPDATE delivered SET created_at = '2020-01-01 00:00:00'")
        service.store._conn.commit()
        reopened = Store(path)
        self.assertTrue(reopened.was_delivered("dm", "velha1"))
        self.assertTrue(reopened.was_delivered("dm", "n1"))
        service.stop()

    def test_entrega_sem_id_do_atto_tambem_e_permanente(self):
        service, _, chatwoot = _service()
        chatwoot.create_message.return_value = {}
        msg = {"id": "m1", "kind": "text", "text": "Oi", "from_me": False}
        self.assertTrue(service.handle_dm_message(CHAT, msg))
        service.store.release_delivered("dm", ["m1"])
        self.assertTrue(service.store.was_delivered("dm", "m1"))
        service.stop()
