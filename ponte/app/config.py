"""Configuração da ponte TikTok <-> Chatwoot.

Tudo vem de variável de ambiente (arquivo .env no deploy). Nada de segredo
em código. Se faltar algo obrigatório, a ponte recusa subir e diz o que
falta — falhar alto é melhor que subir muda e não entregar nada.
"""

import os


class ConfigError(Exception):
    pass


# Versões padrão da automática de espera: direta, sem citar produto,
# chamando para o WhatsApp. A tela pode editar (uma por linha).
DEFAULT_AUTO_MESSAGE_TEXTS = (
    "Oi, tudo bem? Se quiser conversar melhor, me chama no WhatsApp 31 99177-7947 que consigo te dar mais atenção por lá.",
    "Oi, tudo bem? Para a gente conversar com calma, me chama no WhatsApp 31 99177-7947.",
    "Oi! Se quiser, me chama no WhatsApp 31 99177-7947 que consigo te atender melhor por lá.",
    "Oi, tudo bem? Aqui a caixa fica congestionada. Me chama no WhatsApp 31 99177-7947 que te dou mais atenção.",
    "Oi! Por aqui as mensagens se acumulam. Se quiser conversar, chama no WhatsApp 31 99177-7947.",
    "Oi, tudo bem? Me chama no WhatsApp 31 99177-7947, por favor. Lá consigo te responder melhor.",
    "Oi! Para não te deixar esperando, se quiser me chama no WhatsApp 31 99177-7947.",
    "Oi, tudo bem? Vamos conversar pelo WhatsApp 31 99177-7947? Consigo te atender melhor por lá.",
)


def parse_auto_message_texts(raw):
    """Uma versão por linha (ou separadas por | no .env)."""
    text = str(raw or "").replace("\\n", "\n")
    parts = []
    for chunk in text.replace("|", "\n").splitlines():
        chunk = chunk.strip()
        if chunk and chunk not in parts:
            parts.append(chunk)
    return parts


class Config:
    def __init__(self, values):
        self.tiksocket_url = values.get("TIKSOCKET_URL", "http://tiksocket:8787").rstrip("/")
        self.tiksocket_token = values.get("TIKSOCKET_TOKEN", "")
        self.tiktok_account = values.get("TIKTOK_ACCOUNT", "default")
        self.chatwoot_url = values.get("CHATWOOT_URL", "").rstrip("/")
        self.chatwoot_inbox_identifier = str(values.get("CHATWOOT_INBOX_IDENTIFIER", "") or "").strip()
        self.chatwoot_webhook_secret = str(values.get("CHATWOOT_WEBHOOK_SECRET", "") or "").strip().strip(chr(34)+chr(39)).strip()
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
        # Automática de espera: só entra se ninguém responder dentro
        # do prazo (5 min por padrão), sorteando uma das versões
        # (só texto, cada uma até 150). Desligada por padrão; a tela
        # pode ligar/editar tempo, textos e intervalo anti-rajada.
        _auto_raw = str(values.get("AUTO_MESSAGE_ENABLED", "") or "").strip()
        # AUTO_MESSAGE_ENABLED=false explícito é trava geral: vence o
        # estado salvo da tela (SQLite) e nada agenda/dispara. Vazio =
        # a tela manda; true = permite, a tela pode desligar.
        self.auto_message_env_locked_off = _auto_raw.lower() in (
            "0", "false", "no", "nao", "não", "off")
        self.auto_message_enabled = _auto_raw.lower() in (
            "1", "true", "yes", "sim", "on")
        raw_texts = values.get("AUTO_MESSAGE_TEXTS", "")
        if not str(raw_texts or "").strip():
            raw_texts = values.get("AUTO_MESSAGE_TEXT", "")
        self.auto_message_texts = parse_auto_message_texts(raw_texts) or list(
            DEFAULT_AUTO_MESSAGE_TEXTS)
        self.auto_message_text = "\n".join(self.auto_message_texts)
        self.auto_message_delay_minutes = float(
            values.get("AUTO_MESSAGE_DELAY_MINUTES", "5"))
        # Só para testes locais sem rede; produção usa minutos.
        self.auto_message_delay_seconds = float(
            values.get("AUTO_MESSAGE_DELAY_SECONDS", "0"))
        self.auto_message_cooldown_minutes = float(
            values.get("AUTO_MESSAGE_COOLDOWN_MINUTES", "60"))
        # Ritmo anti-rajada entre automáticas de conversas diferentes.
        self.auto_message_min_interval_seconds = float(
            values.get("AUTO_MESSAGE_MIN_INTERVAL_SECONDS", "20"))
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
        for text in self.auto_message_texts:
            if len(text) > 150:
                raise ConfigError(
                    "uma versão da mensagem automática tem mais de 150 "
                    "caracteres; cada versão é só texto, até 150."
                )
        if not (0 < self.auto_message_delay_minutes <= 1440):
            raise ConfigError("AUTO_MESSAGE_DELAY_MINUTES deve ficar entre 0 e 1440.")
        if not (0 <= self.auto_message_cooldown_minutes <= 10080):
            raise ConfigError("AUTO_MESSAGE_COOLDOWN_MINUTES deve ficar entre 0 e 10080.")
        if not (0 <= self.auto_message_min_interval_seconds <= 3600):
            raise ConfigError("AUTO_MESSAGE_MIN_INTERVAL_SECONDS deve ficar entre 0 e 3600.")


def load_config():
    return Config(dict(os.environ))
