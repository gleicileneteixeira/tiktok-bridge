"""Multi-contas no MESMO robô/painel (pedido da Gleice, 2026-12-26).

Não instala robô novo por conta: este gerenciador sobe, dentro do
mesmo processo da ponte, um serviço separado por conta ativa:

- sessão própria no TikSocket (session_name = nome da conta lá;
  a API do TikSocket já é /api/accounts/{nome}/...);
- caixa/token próprios no ATTO (identifier + secret da caixa dela);
- banquinho próprio (data_dir/contas/<session>/bridge.db): IDs,
  conversas, configurações e automática de uma conta nunca misturam
  com os da outra;
- escuta (SSE) + vigia de 60s próprios; comentários automáticos
  por conta, ligados no painel dela, sem ir para o ATTO.

A conta atual (padrão) entra pronta de fora e NÃO é tocada: mesmo
serviço, mesma sessão, mesma caixa, mesmo banco de sempre. Conta
nova só nasce ativa com caixa+secret dela; sem isso fica preparada
e desligada (store.create_prepared_account), sem login/worker.

Peso: cada conta ativa abre um navegador escondido no TikSocket,
então muitas contas pesam — é o custo de cada sessão separada.
"""

import copy
import os
import threading

from .chatwoot import ChatwootClient
from .service import BridgeService
from .store import Store
from .tiksocket_client import TikSocketClient


class AccountManager:
    def __init__(self, config, default_service, start_threads=True,
                 service_factory=None):
        self.config = config
        self.default_service = default_service
        self.start_threads = start_threads
        self._factory = service_factory or self._build_service
        self._lock = threading.RLock()
        self._services = {}
        default_id = getattr(default_service.store, "default_account_id", 1)
        default_service.account_id = default_id
        default_service.account_name = "Conta atual"
        default_service.account_manager = self
        self._services[default_id] = default_service

    # -- consulta --------------------------------------------------------

    @property
    def default_id(self):
        return self.default_service.account_id

    def get(self, account_id):
        """Serviço da conta pedida; desconhecida/preparada = atual."""
        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            return self.default_service
        with self._lock:
            return self._services.get(account_id, self.default_service)

    def services(self):
        with self._lock:
            return list(self._services.values())

    def accounts(self):
        """Lista para o painel (sem segredo), padrão primeiro."""
        return self.default_service.store.list_accounts()

    # -- subida ----------------------------------------------------------

    def load_existing(self):
        """Sobe as contas ativas já cadastradas (reinício da ponte)."""
        store = self.default_service.store
        started = []
        for account in store.list_active_accounts():
            secret = store.decrypt_connection_secret(
                account.get("secret_encrypted"))
            try:
                service = self._spawn(account, secret=secret)
            except Exception as exc:  # noqa: BLE001 - uma conta não derruba as outras
                self.default_service.note(
                    f"Conta {account['name']} não subiu: {exc}; "
                    "as outras seguem atendendo.")
                continue
            started.append(service)
        return started

    def add_account(self, name, username="", inbox_identifier="",
                    webhook_secret=""):
        """Adiciona conta ATIVA e sobe o serviço dela na hora.

        Exige caixa+secret dela (token de conexão com o ATTO). O
        login (QR) dela é feito depois, no painel dela (?conta=id),
        sem tocar na sessão da conta atual.
        """
        store = self.default_service.store
        self._check_limit()
        account = store.create_active_account(
            name, username, inbox_identifier=inbox_identifier,
            webhook_secret=webhook_secret,
            base_url=self.config.chatwoot_url)
        service = self._spawn(account, secret=webhook_secret)
        self.default_service.note(
            f"Conta nova ativa: {account['name']} "
            f"(sessão {account['session_name']}, caixa própria); "
            "conta atual intacta.")
        return account

    def _check_limit(self):
        """Limite do painel: 3 contas no total (atual + novas).

        Até 3 vai bem; mais pesa. Liberar mais é opção de código:
        BRIDGE_MAX_ACCOUNTS=5 no .env (0 = sem limite).
        """
        limit = int(getattr(self.config, "max_accounts", 3) or 0)
        if limit <= 0:
            return
        total = len(self.accounts())
        if total >= limit:
            raise ValueError(
                f"limite de {limit} contas no painel atingido "
                f"({total} cadastradas): até {limit} vai bem, mais "
                "pesa porque cada conta abre um navegador escondido. "
                "Para liberar mais, BRIDGE_MAX_ACCOUNTS no .env.")

    def _spawn(self, account, secret=""):
        with self._lock:
            existing = self._services.get(account["id"])
            if existing is not None:
                return existing
            service = self._factory(account, secret)
            service.account_id = account["id"]
            service.account_name = account.get("name") or "Conta"
            service.account_manager = self
            self._services[account["id"]] = service
        if self.start_threads:
            session = account["session_name"]
            threading.Thread(target=service.sse_loop,
                             name=f"conta-{session}-sse",
                             daemon=True).start()
            threading.Thread(target=service.watchdog_loop,
                             name=f"conta-{session}-vigia",
                             daemon=True).start()
            threading.Thread(target=service.comment_loop,
                             name=f"conta-{session}-comentarios",
                             daemon=True).start()
            threading.Thread(target=service.requests_loop,
                             name=f"conta-{session}-solicitacoes",
                             daemon=True).start()
        return service

    def _build_service(self, account, secret=""):
        config = copy.copy(self.config)
        config.tiktok_account = account["session_name"]
        config.chatwoot_inbox_identifier = account.get(
            "inbox_identifier") or ""
        if account.get("base_url"):
            config.chatwoot_url = account["base_url"].rstrip("/")
        # Banquinho próprio da conta: IDs/conversas/configurações
        # separados, no mesmo volume de dados.
        config.data_dir = os.path.join(
            self.config.data_dir, "contas", account["session_name"])
        os.makedirs(config.data_dir, exist_ok=True)
        store = Store(
            os.path.join(config.data_dir, "bridge.db"),
            account_session=account["session_name"],
            chatwoot_url=config.chatwoot_url,
            master_key=getattr(config, "bridge_master_key", ""))
        # Secret da caixa dela: grava no banquinho dela (state, igual
        # ao da conta atual); no reinício, lê de lá se não vier do
        # cadastro criptografado.
        registered = store.registered_inbox() or {}
        secret = secret or registered.get("secret") or ""
        if config.chatwoot_inbox_identifier and secret:
            store.save_registered_inbox(
                config.chatwoot_inbox_identifier, secret)
        config.chatwoot_webhook_secret = secret
        tiktok = TikSocketClient(
            config.tiksocket_url, config.tiksocket_token,
            account["session_name"])
        chatwoot = ChatwootClient(
            config.chatwoot_url, config.chatwoot_inbox_identifier)
        service = BridgeService(config, store, tiktok, chatwoot)
        chatwoot.set_identifier_source(service.effective_inbox_identifier)
        return service
