"""Configuração da ponte TikTok <-> Chatwoot.

Tudo vem de variável de ambiente (arquivo .env no deploy). Nada de segredo
em código. Se faltar algo obrigatório, a ponte recusa subir e diz o que
falta — falhar alto é melhor que subir muda e não entregar nada.
"""

import os


class ConfigError(Exception):
    pass


class Config:
    def __init__(self, values):
        self.tiksocket_url = values.get("TIKSOCKET_URL", "http://tiksocket:8787").rstrip("/")
        self.tiksocket_token = values.get("TIKSOCKET_TOKEN", "")
        self.tiktok_account = values.get("TIKTOK_ACCOUNT", "default")
        self.chatwoot_url = values.get("CHATWOOT_URL", "").rstrip("/")
        self.chatwoot_inbox_identifier = values.get("CHATWOOT_INBOX_IDENTIFIER", "")
        self.chatwoot_webhook_secret = values.get("CHATWOOT_WEBHOOK_SECRET", "")
        self.bridge_host = values.get("BRIDGE_HOST", "0.0.0.0")
        self.bridge_port = int(values.get("BRIDGE_PORT", "8080"))
        self.bridge_status_token = values.get("BRIDGE_STATUS_TOKEN", "")
        # Chave mestra que criptografa segredos de conexão no banco
        # (multi-conta). Opcional neste PR: sem ela, o secret segue só
        # na tabela state, como no fluxo atual.
        self.bridge_master_key = values.get("BRIDGE_MASTER_KEY", "")
        self.data_dir = values.get("BRIDGE_DATA_DIR", "/data")
        # DM-only por padrão (decisão da Gleice, 2026-12-24): nenhuma
        # varredura de comentários/vídeos/notificações. Só religar com
        # COMMENTS_ENABLED=true por ordem explícita dela.
        self.comments_enabled = str(
            values.get("COMMENTS_ENABLED", "false")
        ).strip().lower() in ("1", "true", "yes", "sim", "on")
        self.comment_poll_seconds = int(values.get("COMMENT_POLL_SECONDS", "300"))
        self.comment_block_words = values.get("COMMENT_BLOCK_WORDS", "")
        # Caixinha unificada: a própria ponte serve o painel visual em
        # /caixinha (sem segundo serviço/robô). Enter para enviar é
        # opcional e pode ser trocado na tela de configurações.
        self.caixinha_enter_to_send = str(
            values.get("CAIXINHA_ENTER_TO_SEND", "true")
        ).strip().lower() in ("1", "true", "yes", "sim", "on")
        # Mensagem automática única (só texto, até 150 caracteres),
        # desligada por padrão. A tela pode ligar/editar; o valor daqui
        # é só o padrão inicial.
        self.auto_message_enabled = str(
            values.get("AUTO_MESSAGE_ENABLED", "false")
        ).strip().lower() in ("1", "true", "yes", "sim", "on")
        self.auto_message_text = str(values.get("AUTO_MESSAGE_TEXT", "")).strip()
        self.log_level = values.get("LOG_LEVEL", "INFO").upper()
        self._check()

    @property
    def sqlite_path(self):
        os.makedirs(self.data_dir, exist_ok=True)
        return os.path.join(self.data_dir, "bridge.db")

    def _check(self):
        # CHATWOOT_INBOX_IDENTIFIER e CHATWOOT_WEBHOOK_SECRET são
        # opcionais: a caixa pode ser cadastrada depois da ponte subir,
        # pelo endpoint POST /register-inbox. Só TIKSOCKET_TOKEN e
        # CHATWOOT_URL continuam obrigatórios.
        missing = []
        if not self.tiksocket_token:
            missing.append("TIKSOCKET_TOKEN")
        if not self.chatwoot_url:
            missing.append("CHATWOOT_URL")
        if missing:
            raise ConfigError(
                "Variáveis de ambiente obrigatórias não definidas: " + ", ".join(missing)
            )
        if len(self.auto_message_text) > 150:
            raise ConfigError(
                "AUTO_MESSAGE_TEXT tem mais de 150 caracteres; "
                "a mensagem automática é uma só, só texto, até 150."
            )
        if self.auto_message_enabled and not self.auto_message_text:
            raise ConfigError(
                "AUTO_MESSAGE_ENABLED=true sem AUTO_MESSAGE_TEXT: "
                "escreva a mensagem automática ou desligue."
            )


def load_config():
    return Config(dict(os.environ))
