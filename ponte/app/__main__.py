"""Ponto de entrada da ponte TikTok <-> Chatwoot.

Sobe:
- a escuta de DMs (SSE do TikSocket, com reconexão);
- o servidor HTTP (webhook do Chatwoot + página de status);
- o poll de comentários (thread sempre viva para leitura, mesmo com
  a automática desligada; ligada, responde direto no TikTok no
  período escolhido, sem criar conversa no ATTO).

Se a configuração estiver incompleta, o processo morre na hora e diz o
que falta. Se o TikSocket estiver fora do ar na largada, a ponte sobe
mesmo assim e fica tentando reconectar (o TikSocket pode subir depois).
"""

import logging
import sys
import threading

from .accounts import AccountManager
from .chatwoot import ChatwootClient
from .config import ConfigError, load_config
from .server import BridgeHTTPServer
from .service import BridgeService
from .store import Store
from .tiksocket_client import TikSocketClient


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"ERRO DE CONFIGURAÇÃO: {exc}", file=sys.stderr)
        sys.exit(2)
    logging.getLogger().setLevel(config.log_level)

    store = Store(
        config.sqlite_path,
        account_session=config.tiktok_account,
        chatwoot_url=config.chatwoot_url,
        master_key=config.bridge_master_key,
    )
    tiktok = TikSocketClient(config.tiksocket_url, config.tiksocket_token, config.tiktok_account)
    chatwoot = ChatwootClient(config.chatwoot_url, config.chatwoot_inbox_identifier)
    service = BridgeService(config, store, tiktok, chatwoot)
    # O identifier é resolvido a cada chamada (env primeiro, senão o
    # cadastro via /register-inbox), então a caixa pode chegar depois
    # da ponte subir sem precisar reiniciar.
    chatwoot.set_identifier_source(service.effective_inbox_identifier)

    try:
        tiktok.health()
        service.note("TikSocket respondeu ao health check.")
    except Exception as exc:  # noqa: BLE001 - sobe mesmo assim, o SSE tenta de novo
        service.note(f"TikSocket não respondeu na largada ({exc}); tentando reconectar.")

    # Multi-contas no mesmo robô: a atual sobe como sempre; contas
    # ativas cadastradas sobem separadas (sessão/caixa/banquinho
    # próprios) e o painel troca pelo seletor (?conta=id).
    manager = AccountManager(config, service)
    manager.load_existing()
    threading.Thread(target=service.sse_loop, name="sse", daemon=True).start()
    threading.Thread(target=service.watchdog_loop, name="vigia-dm", daemon=True).start()
    threading.Thread(target=service.retry_loop, name="reenvio-automatico", daemon=True).start()
    threading.Thread(target=service.comment_loop, name="comentarios", daemon=True).start()
    threading.Thread(target=service.requests_loop, name="solicitacoes", daemon=True).start()
    if not service.comment_auto_enabled:
        service.note("Automática de comentários desligada: leitura viva na aba Comentários, sem responder sozinho")
    BridgeHTTPServer(config, service, account_manager=manager).start()


if __name__ == "__main__":
    main()
