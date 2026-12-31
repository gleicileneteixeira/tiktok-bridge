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


# Exemplos editáveis dos fluxos (2026-12-26, pedido dela): já vêm
# preenchidos na tela para ela ver como funciona e só editar. Exemplo
# preenchido NÃO liga nada: DM/comentários continuam desligados até
# ela ligar na tela (ligar comentários na tela liga a varredura).
DEFAULT_COMMENT_AUTO_KEYWORDS = ("kit", "preço", "valor", "quero")
DEFAULT_COMMENT_AUTO_TEXTS = (
    "Oi, {usuario}! Me chama no WhatsApp 31 99177-7947 que te explico melhor por lá.",
    "Oi, {usuario}! Para saber mais, chama no WhatsApp 31 99177-7947.",
    "{usuario}, me chama no WhatsApp 31 99177-7947 que consigo te atender melhor.",
)
DEFAULT_AUTO_UNKNOWN_TEXTS = (
    "Oi! Não entendi direitinho. Me chama no WhatsApp 31 99177-7947 que te ajudo por lá.",
    "Oi, tudo bem? Me chama no WhatsApp 31 99177-7947 que consigo te atender melhor por lá.",
)
# Fluxo comentário -> DM (pedido dela, 2026-12-28): exemplos
# editáveis, só exibição até salvar. Sem preço/promessa; ela cola o
# link dela no texto do DM se quiser. O aviso no comentário só sai
# depois do DM confirmado (nunca dizer "te enviei" sem enviar).
DEFAULT_COMMENT_DM_TEXTS = (
    "Oi, {nome}! Vi seu comentário e te chamei aqui no DM para te "
    "explicar melhor. Se preferir, me chama no WhatsApp 31 99177-7947.",
    "Oi! Vi que você comentou no vídeo. Te explico melhor por aqui; "
    "qualquer coisa, me chama no WhatsApp 31 99177-7947.",
)
DEFAULT_COMMENT_DM_NOTICE_TEXTS = (
    "Oi, {usuario}! Te enviei no DM. Qualquer coisa, me chama no WhatsApp 31 99177-7947.",
    "{usuario}, te chamei no DM. Se preferir, chama no WhatsApp 31 99177-7947.",
)

COMMENT_AUTO_MODES = ("comentario", "dm")
COMMENT_DM_FALLBACKS = ("nenhum", "comentario_whatsapp")
# Comentários no ATTO (pedido dela, 2026-12-31): escolha separada da
# resposta automática. None = ainda não escolheu (não envia, sem
# padrão escondido); depois a escolha salva no painel manda.
COMMENT_ATTO_FILTERS = ("nao_enviar", "todos", "palavra_chave", "aguardando")


def normalize_comment_atto_filter(raw):
    if raw in (None, ""):
        return None
    value = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "nao_enviar": "nao_enviar", "não_enviar": "nao_enviar",
        "nenhum": "nao_enviar", "desligado": "nao_enviar",
        "todos": "todos", "todas": "todos",
        "palavra_chave": "palavra_chave", "gatilho": "palavra_chave",
        "com_palavra_chave": "palavra_chave",
        "aguardando": "aguardando",
        "aguardando_resposta": "aguardando",
    }
    return aliases.get(value)


def normalize_comment_auto_mode(raw):
    value = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "comentario": "comentario", "responder_comentario": "comentario",
        "dm": "dm", "enviar_dm": "dm", "comentario_dm": "dm",
    }
    return aliases.get(value, "comentario")


def normalize_comment_dm_fallback(raw):
    value = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "nenhum": "nenhum", "nao_responder": "nenhum",
        "comentario_whatsapp": "comentario_whatsapp",
        "whatsapp": "comentario_whatsapp",
    }
    return aliases.get(value, "nenhum")


AUTO_MESSAGE_MODES = ("primeira", "cada_mensagem")


def normalize_auto_message_mode(raw):
    """Modo da automática DM; desconhecido volta ao comportamento atual."""
    value = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "primeira": "primeira", "primeira_mensagem": "primeira",
        "so_primeira": "primeira", "só_primeira": "primeira",
        "cada": "cada_mensagem", "cada_mensagem": "cada_mensagem",
        "toda_mensagem": "cada_mensagem", "todas": "cada_mensagem",
    }
    return aliases.get(value, "cada_mensagem")


def parse_keywords(raw):
    """Palavras-chave: uma por linha ou separadas por vírgula/;/|."""
    text = str(raw or "").replace("\\n", "\n")
    parts = []
    for chunk in text.replace(";", "\n").replace(",", "\n").replace("|", "\n").splitlines():
        chunk = chunk.strip().strip("#").strip()
        if chunk and chunk.lower() not in [x.lower() for x in parts]:
            parts.append(chunk)
    return parts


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
        # Login do painel (usuário/senha, sem link com token): padrão
        # admin/adminadmin, trocável na stack/.env e na tela de
        # Configurações (a da tela fica guardada no robô e vale mais).
        self.panel_user = str(values.get("BRIDGE_PANEL_USER", "") or "").strip()
        self.panel_password = str(values.get("BRIDGE_PANEL_PASSWORD", "") or "")
        # Chave mestra que criptografa segredos de conexão no banco
        # (multi-conta). Opcional neste PR: sem ela, o secret segue só
        # na tabela state, como no fluxo atual.
        self.bridge_master_key = values.get("BRIDGE_MASTER_KEY", "")
        # Multi-contas: até 3 contas no painel vai bem; mais que isso
        # pesa (cada conta abre um navegador escondido). A Gleice usa
        # 2. Para liberar mais, BRIDGE_MAX_ACCOUNTS=5 (0 = sem limite).
        try:
            self.max_accounts = int(values.get("BRIDGE_MAX_ACCOUNTS", "3"))
        except (TypeError, ValueError):
            self.max_accounts = 3
        self.data_dir = values.get("BRIDGE_DATA_DIR", "/data")
        # Leitura de comentários é sempre viva (2026-12-29):
        # COMMENTS_ENABLED=false não esconde comentário nem a aba.
        # Automática ligada no painel responde direto no TikTok no
        # período escolhido ao ligar. Comentário só vai ao ATTO se
        # ela escolher o filtro no painel (separado da automática).
        self.comments_enabled = str(
            values.get("COMMENTS_ENABLED", "false")
        ).strip().lower() in ("1", "true", "yes", "sim", "on")
        # Modo leve é o padrão (PC esquentando, 2026-12-31): DM é
        # prioridade; comentários/visto/solicitações em fundo ficam
        # pausados até ela ligar as leituras pesadas no painel.
        self.light_mode = str(
            values.get("BRIDGE_LIGHT_MODE", "true") or "true"
        ).strip().lower() not in ("0", "false", "no", "nao", "não", "off")
        self.comment_poll_seconds = max(3600, int(values.get("COMMENT_POLL_SECONDS", "3600") or 3600))
        self.comment_atto_filter = normalize_comment_atto_filter(
            values.get("COMMENT_ATTO_FILTER", ""))
        # Responder com IA: só sugestão para ela aprovar/editar.
        # Provedor OpenAI-compatível; chave nunca vai para tela/log.
        from .ai_reply import normalize_ai_provider
        self.comment_ai_provider = normalize_ai_provider(
            values.get("COMMENT_AI_PROVIDER", "openrouter"))
        self.comment_ai_api_key = str(
            values.get("COMMENT_AI_API_KEY", "") or "").strip()
        self.comment_ai_model = str(
            values.get("COMMENT_AI_MODEL", "") or "").strip()
        self.comment_ai_base_url = str(
            values.get("COMMENT_AI_BASE_URL", "") or "").strip()
        self.comment_block_words = values.get("COMMENT_BLOCK_WORDS", "")
        # Fonte das ações de comentário: robo (hoje) ou api_official
        # (estrutura pronta, conexão ainda não — falha visível).
        from .comment_actions import normalize_comment_action_source
        self.comment_action_source = normalize_comment_action_source(
            values.get("COMMENT_ACTION_SOURCE", "robo"))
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
        # A tela manda (2026-12-28): AUTO_MESSAGE_ENABLED é só o
        # estado inicial quando ainda não há escolha salva no painel.
        # false/vazio nasce desligada, true nasce ligada; depois de
        # salvar em Fluxo/Automação, o estado da tela vence o .env —
        # inclusive ligar com false no ambiente/stack.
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
        # Opção dela (2026-12-26): automática DM só na primeira
        # mensagem da conversa OU a cada mensagem recebida. Padrão
        # cada_mensagem preserva a regra anterior (novo episódio sem
        # resposta pode disparar de novo, com espera/cooldown).
        self.auto_message_mode = normalize_auto_message_mode(
            values.get("AUTO_MESSAGE_MODE", "cada_mensagem"))
        # Automática de comentários por palavras-chave: desligada por
        # padrão; ligar no painel liga a varredura e responde direto
        # no TikTok. Aparecer no ATTO é escolha separada no painel.
        self.comment_auto_enabled = str(
            values.get("COMMENT_AUTO_ENABLED", "false")
        ).strip().lower() in ("1", "true", "yes", "sim", "on")
        # Exemplos de comentários/desconhecida são só exibição na tela
        # (service.caixinha_settings): efetivo vazio até ela salvar.
        self.comment_auto_keywords = parse_keywords(
            values.get("COMMENT_AUTO_KEYWORDS", ""))
        _comment_texts = values.get("COMMENT_AUTO_TEXTS", "")
        if not str(_comment_texts or "").strip():
            _comment_texts = values.get("COMMENT_AUTO_TEXT", "")
        self.comment_auto_texts = parse_auto_message_texts(_comment_texts)
        self.comment_auto_text = "\n".join(self.comment_auto_texts)
        # Modo dos comentários: "comentario" (atual, responde no
        # comentário) ou "dm" (abre o DM da pessoa pelo @, envia e
        # só depois avisa no comentário). Padrão preserva o atual.
        self.comment_auto_mode = normalize_comment_auto_mode(
            values.get("COMMENT_AUTO_MODE", "comentario"))
        self.comment_dm_texts = parse_auto_message_texts(
            values.get("COMMENT_DM_TEXTS", ""))
        self.comment_dm_text = "\n".join(self.comment_dm_texts)
        self.comment_dm_notice_texts = parse_auto_message_texts(
            values.get("COMMENT_DM_NOTICE_TEXTS", ""))
        self.comment_dm_notice_text = "\n".join(
            self.comment_dm_notice_texts)
        # Se o DM falhar/bloquear: padrão seguro é não responder o
        # comentário (só registrar a falha); ela pode escolher
        # responder chamando para o WhatsApp.
        self.comment_dm_fallback = normalize_comment_dm_fallback(
            values.get("COMMENT_DM_FALLBACK", "nenhum"))
        # Curtir o comentário da pessoa e a própria resposta no
        # fluxo comentário -> DM (engajamento). Nasce ligada nesse
        # modo; ela desliga na tela. Falha de curtida não trava.
        _like_raw = str(
            values.get("COMMENT_LIKE_ENABLED", "") or "").strip().lower()
        self.comment_like_enabled = _like_raw not in (
            "0", "false", "no", "nao", "não", "off")
        # Aceitar solicitações: no modo leve nasce desligado em
        # fundo; a escolha dela no painel + leituras pesadas ligadas
        # é que vale. Aviso: aceitar todas também deixa spam entrar.
        _accept_raw = str(
            values.get("ACCEPT_MESSAGE_REQUESTS", "") or "").strip().lower()
        self.accept_message_requests = _accept_raw in (
            "1", "true", "yes", "sim", "on")
        # Visto silencioso em fundo: nasce desligado no modo leve
        # (a carona nas leituras que já acontecem e o visto por
        # resposta continuam sem custo extra).
        _seen_raw = str(
            values.get("SEEN_WATCH_ENABLED", "") or "").strip().lower()
        self.seen_watch_enabled = _seen_raw in (
            "1", "true", "yes", "sim", "on")
        # Gatilhos da automática (DM e comentários) + tempo/filtros.
        # Padrões preservam o comportamento anterior: DM aciona em
        # qualquer mensagem, comentários por palavra contida, humano
        # responder cancela a pendente, conversa continua aberta.
        from .triggers import normalize_trigger_type, parse_ignore_list
        self.auto_trigger_type = normalize_trigger_type(
            values.get("AUTO_TRIGGER_TYPE", "todas"))
        self.auto_trigger_keywords = parse_keywords(
            values.get("AUTO_TRIGGER_KEYWORDS", ""))
        self.auto_trigger_regex = str(
            values.get("AUTO_TRIGGER_REGEX", "") or "").strip()
        self.comment_trigger_type = normalize_trigger_type(
            values.get("COMMENT_TRIGGER_TYPE", "contem"), default="contem")
        self.comment_trigger_regex = str(
            values.get("COMMENT_TRIGGER_REGEX", "") or "").strip()
        # Sessão expira após X minutos sem atividade e recomeça do
        # zero (0 = nunca expira, padrão que preserva o atual).
        self.auto_expire_minutes = float(
            values.get("AUTO_EXPIRE_MINUTES", "0"))
        # Espera após a última mensagem juntando várias curtas numa
        # automática só (segundos; 0 = desligado).
        self.auto_debounce_seconds = float(
            values.get("AUTO_DEBOUNCE_SECONDS", "0"))
        # Atraso simulando digitação antes de enviar (ms; 0 = sem).
        self.auto_typing_delay_ms = float(
            values.get("AUTO_TYPING_DELAY_MS", "0"))
        # Resposta quando o gatilho de palavra/regex não casa. Vem com
        # exemplos editáveis; ela apaga na tela se não quiser responder
        # (vazio salvo na tela = não responde). Sozinho não dispara:
        # só entra com a automática ligada e gatilho de palavra/regex.
        self.auto_unknown_texts = parse_auto_message_texts(
            values.get("AUTO_UNKNOWN_TEXTS", ""))
        self.auto_unknown_text = "\n".join(self.auto_unknown_texts)
        # Palavra de saída: pausa o robô na conversa (ex.: #sair).
        self.auto_finish_keywords = parse_keywords(
            values.get("AUTO_FINISH_KEYWORDS", ""))
        def _flag(name, default):
            raw = str(values.get(name, "") or "").strip().lower()
            if not raw:
                return default
            return raw in ("1", "true", "yes", "sim", "on")
        # Minhas próprias mensagens também acionam/pausam o robô.
        self.auto_listening_from_me = _flag(
            "AUTO_LISTENING_FROM_ME", False)
        # Humano respondeu: pausa/cancela a automática pendente.
        self.auto_stop_bot_from_me = _flag("AUTO_STOP_BOT_FROM_ME", True)
        # Manter a conversa aberta após a automática (senão encerra a
        # sessão do robô naquela conversa até expirar).
        self.auto_keep_open = _flag("AUTO_KEEP_OPEN", True)
        # IDs de conversa/comentário ou @ que o robô ignora.
        self.auto_ignore_list = parse_ignore_list(
            values.get("AUTO_IGNORE_LIST", ""))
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
        for text in (self.auto_message_texts + self.comment_auto_texts
                     + self.auto_unknown_texts
                     + self.comment_dm_notice_texts):
            if len(text) > 150:
                raise ConfigError(
                    "uma versão da mensagem automática tem mais de 150 "
                    "caracteres; cada versão é só texto, até 150."
                )
        for text in self.comment_dm_texts:
            if len(text) > 1000:
                raise ConfigError(
                    "uma versão do DM dos comentários tem mais de 1000 "
                    "caracteres; resuma o texto (link pode ir junto)."
                )
        if not (0 < self.auto_message_delay_minutes <= 1440):
            raise ConfigError("AUTO_MESSAGE_DELAY_MINUTES deve ficar entre 0 e 1440.")
        if not (0 <= self.auto_message_cooldown_minutes <= 10080):
            raise ConfigError("AUTO_MESSAGE_COOLDOWN_MINUTES deve ficar entre 0 e 10080.")
        if not (0 <= self.auto_message_min_interval_seconds <= 3600):
            raise ConfigError("AUTO_MESSAGE_MIN_INTERVAL_SECONDS deve ficar entre 0 e 3600.")
        if not (0 <= self.auto_expire_minutes <= 10080):
            raise ConfigError("AUTO_EXPIRE_MINUTES deve ficar entre 0 e 10080.")
        if not (0 <= self.auto_debounce_seconds <= 3600):
            raise ConfigError("AUTO_DEBOUNCE_SECONDS deve ficar entre 0 e 3600.")
        if not (0 <= self.auto_typing_delay_ms <= 10000):
            raise ConfigError("AUTO_TYPING_DELAY_MS deve ficar entre 0 e 10000.")
        from .triggers import validate_regex
        for kind, pattern in (
                (self.auto_trigger_type, self.auto_trigger_regex),
                (self.comment_trigger_type, self.comment_trigger_regex)):
            if kind == "regex":
                try:
                    validate_regex(pattern)
                except ValueError as exc:
                    raise ConfigError(str(exc)) from exc


def load_config():
    return Config(dict(os.environ))
