"""Mensagens chegadas com o PC desligado (ex.: à noite).

O corte normal de 24 h existe para mensagem antiga de semanas não entrar
carimbada com a hora da entrega. Mas quando a ponte fica off-line, o que
chegou nesse intervalo precisa entrar ao ligar de novo, mesmo depois de
24 h, respeitando o teto de recuperação de 7 dias. Também cobre conversa
que já foi lida no celular (unread=false): a mudança de prévia/data
(chat_sig) marca que há novidade.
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

CHAT_ID = "0:1:111:222"
CHAT = {"id": CHAT_ID, "name": "Maria", "preview": "oi",
        "date": "12/29/2026", "unread": False}


def _service(data_dir=None):
    config = Config({
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_DATA_DIR": data_dir or tempfile.mkdtemp(),
        "AUTO_MESSAGE_ENABLED": "false",
    })
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    chatwoot.ensure_conversation.return_value = 7
    chatwoot.create_message.return_value = {"id": 99}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot


def _msg(mid, text, at):
    return {"id": mid, "kind": "text", "text": text, "from_me": False,
            "at": at}


def _texts(chatwoot):
    return [c.args[2] for c in chatwoot.create_message.call_args_list]


class TestRecuperaOffline(unittest.TestCase):
    def test_pc_desligado_mais_de_24h_entrega_ao_voltar(self):
        service, tiktok, chatwoot = _service()
        agora = time.time()
        # Último sinal de vida há 2 dias; mensagem chegou há 30 h.
        service.store.set_state("last_online_at", str(agora - 2 * 86400))
        antiga = _msg("v1", "mensagem de semana passada", agora - 30 * 86400)
        noturna = _msg("n1", "chegou de madrugada", agora - 30 * 3600)
        tiktok.chats.return_value = [dict(CHAT, unread=1)]
        tiktok.messages.return_value = [antiga, noturna]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["chegou de madrugada"])
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["chegou de madrugada"])
        service.stop()

    def test_anterior_ao_ultimo_sinal_de_vida_continua_segurada(self):
        service, tiktok, chatwoot = _service()
        agora = time.time()
        service.store.set_state("last_online_at", str(agora - 2 * 86400))
        antes = _msg("a1", "já conhecida antes de desligar",
                     agora - 2 * 86400 - 3600)
        depois = _msg("n1", "chegou com o PC desligado",
                      agora - 2 * 86400 + 3600)
        tiktok.chats.return_value = [dict(CHAT, unread=2)]
        tiktok.messages.return_value = [antes, depois]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["chegou com o PC desligado"])
        service.stop()

    def test_teto_de_sete_dias_limita_recuperacao(self):
        service, tiktok, chatwoot = _service()
        agora = time.time()
        # Ficou semanas desligado: só recupera os últimos 7 dias.
        service.store.set_state("last_online_at", str(agora - 30 * 86400))
        passou_do_teto = _msg("v1", "muito antiga", agora - 8 * 86400)
        dentro_do_teto = _msg("n1", "ainda recupera", agora - 6 * 86400)
        tiktok.chats.return_value = [dict(CHAT, unread=2)]
        tiktok.messages.return_value = [passou_do_teto, dentro_do_teto]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["ainda recupera"])
        service.stop()

    def test_conversa_lida_no_celular_ainda_detecta_pela_previa(self):
        service, tiktok, chatwoot = _service()
        agora = time.time()
        service.store.set_state("last_online_at", str(agora - 2 * 86400))
        service.store.set_state(
            f"chat_sig:{CHAT_ID}", service._chat_signature(CHAT))
        tiktok.chats.return_value = [dict(
            CHAT, preview="nova pergunta", date="12/29/2026", unread=False)]
        tiktok.messages.return_value = [
            _msg("n1", "nova pergunta", agora - 30 * 3600)]
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["nova pergunta"])
        # Prévia/data atual guardadas: próximo resync sem mudança não lê
        # nem reentrega nada.
        service.resync(force=True)
        self.assertEqual(_texts(chatwoot), ["nova pergunta"])
        service.stop()

    def test_sem_mudanca_nao_le_conversa(self):
        service, tiktok, chatwoot = _service()
        service.store.set_state(
            f"chat_sig:{CHAT_ID}", service._chat_signature(CHAT))
        tiktok.chats.return_value = [dict(CHAT)]
        service.resync(force=True)
        tiktok.messages.assert_not_called()
        service.stop()

    def test_falha_de_entrega_nao_avanca_ultimo_sinal_de_vida(self):
        service, tiktok, chatwoot = _service()
        agora = time.time()
        service.store.set_state("last_online_at", str(agora - 2 * 86400))
        chatwoot.create_message.side_effect = RuntimeError("ATTO fora")
        tiktok.chats.return_value = [dict(CHAT, unread=1)]
        tiktok.messages.return_value = [
            _msg("n1", "chegou de madrugada", agora - 30 * 3600)]
        service.resync(force=True)
        self.assertEqual(
            service.store.get_state("last_online_at"),
            str(agora - 2 * 86400))
        service.stop()


if __name__ == "__main__":
    unittest.main()
