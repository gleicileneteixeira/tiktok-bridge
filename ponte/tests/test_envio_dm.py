"""Correção do envio DM (2026-12-24): typing lento, 502, duplicidade."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402
from app.tiksocket_client import TikSocketError  # noqa: E402


def _service():
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "COMMENT_POLL_SECONDS": "300",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    return BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot), tiktok, chatwoot


def _payload(mid=42, chat_id="0:1:2:3"):
    return {
        "event": "message_created", "message_type": "outgoing", "private": False,
        "id": mid, "content": "Oi",
        "conversation": {"id": 7, "custom_attributes": {
            "tiktok_tipo": "dm", "tiktok_chat_id": chat_id}},
    }


class TestEnvioDm(unittest.TestCase):
    def test_502_retry_mesmo_client_id_e_entrega(self):
        service, tiktok, _ = _service()
        tiktok.send_message.side_effect = [
            TikSocketError(502, "unavailable", "typing timeout"), {"id": "m1"}]
        service.handle_outbound(_payload())
        self.assertEqual(tiktok.send_message.call_count, 2)
        ids = [c.kwargs["client_id"] for c in tiktok.send_message.call_args_list]
        self.assertEqual(ids, ["chatwoot-42", "chatwoot-42"])
        self.assertEqual(service.counters["enviada"], 1)
        self.assertEqual(service.counters["erro"], 0)
        events = [e["event"] for e in service.guard.events]
        self.assertIn("envio_retry", events)
        self.assertIn("envio_entregue", events)

    def test_502_duas_vezes_falha_visivel_e_contador(self):
        service, tiktok, chatwoot = _service()
        service.store.save_display_map(7, "tiktok-user-x")
        tiktok.send_message.side_effect = TikSocketError(502, "unavailable", "x")
        service.handle_outbound(_payload())
        self.assertEqual(tiktok.send_message.call_count, 2)
        self.assertEqual(service.counters["erro"], 1)
        self.assertEqual(service.counters["enviada"], 0)
        chatwoot.create_message.assert_called_once()
        self.assertIn("Não consegui enviar", chatwoot.create_message.call_args[0][2])

    def test_timeout_nunca_repete(self):
        service, tiktok, _ = _service()
        tiktok.send_message.side_effect = TikSocketError(0, "timeout", "incerto")
        service.handle_outbound(_payload())
        self.assertEqual(tiktok.send_message.call_count, 1)
        self.assertEqual(service.counters["erro"], 1)

    def test_webhook_duplicado_nao_envia_duas_vezes(self):
        service, tiktok, _ = _service()
        service.handle_outbound(_payload())
        service.handle_outbound(_payload())
        self.assertEqual(tiktok.send_message.call_count, 1)

    def test_sem_identificador_falha_visivel_sem_enviar(self):
        service, tiktok, chatwoot = _service()
        service.store.save_display_map(7, "tiktok-user-x")
        service.handle_outbound(_payload(chat_id=""))
        tiktok.send_message.assert_not_called()
        self.assertEqual(service.counters["erro"], 1)
        chatwoot.create_message.assert_called_once()

    def test_patch_0003_sem_typing_humano_lento(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        patch = open(os.path.join(
            root, "tiksocket/patches/0003-envio-dm-sem-typing-lento.patch")).read()
        self.assertIn("insert_text", patch)
        self.assertIn("-                await human.type_text(page, line)", patch)
        dockerfile = open(os.path.join(root, "tiksocket/Dockerfile")).read()
        self.assertIn("0003-envio-dm-sem-typing-lento.patch", dockerfile)

    def test_patch_0007_reabre_conversa_no_envio(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        patch = open(os.path.join(
            root, "tiksocket/patches/0007-reabre-conversa-no-envio.patch")).read()
        self.assertIn("page = await self._page()", patch)
        self.assertIn("dm open failed (try %s)", patch)
        self.assertIn("await self._reset()", patch)
        self.assertNotIn("+                await self._open_inbox(fresh=True)", patch)
        dockerfile = open(os.path.join(root, "tiksocket/Dockerfile")).read()
        self.assertIn("0007-reabre-conversa-no-envio.patch", dockerfile)
        self.assertLess(
            dockerfile.index("0006-sessao-nova-contexto-limpo.patch"),
            dockerfile.index("0007-reabre-conversa-no-envio.patch"),
        )


if __name__ == "__main__":
    unittest.main()


class Patch0004Test(unittest.TestCase):
    def test_patch_0004_foco_sem_human_click(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        patch = open(os.path.join(root, "tiksocket/patches/0004-envio-dm-foco-editor.patch")).read()
        dockerfile = open(os.path.join(root, "tiksocket/Dockerfile")).read()
        self.assertIn("box.focus", patch)
        self.assertIn("stage=editor_focus", patch)
        self.assertIn("stage=text_inserted", patch)
        self.assertIn("stage=enter_pressed", patch)
        self.assertNotIn("+            await asyncio.wait_for(human.click", patch)
        self.assertIn("0004-envio-dm-foco-editor.patch", dockerfile)
