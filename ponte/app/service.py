"""Coração da ponte: liga os eventos do TikTok às conversas do Chatwoot.

Fluxos:
- DM chegando: SSE messages.upsert -> contato + conversa + mensagem no
  Chatwoot (API pública). Imagem recebida vai como anexo.
- Comentário chegando: página de comentários do TikTok Studio
  (tiktokstudio/comment, poll leve de 15 min), notificações só de
  reserva, sem varrer vídeos.
  Mesmo com a automática desligada — desligada só
  não responde sozinho. Cada comentário fica no banquinho com estado
  (novo/aguardando/respondido/antigo/ignorado/sem gatilho/falha).
  Automática ligada responde direto no TikTok, no período escolhido
  ao ligar (24h/7/30 dias ou só daqui para frente). Aparecer no ATTO
  é escolha separada no painel (não enviar/todos/palavra-chave/
  aguardando), em conversa separada identificada como comentário.
- Resposta saindo: webhook message_created do Chatwoot -> envia no TikTok.
  DM só aceita texto; resposta de comentário só aceita até 150 caracteres.

Regras de segurança do fluxo:
- mensagem só é marcada como entregue depois que o Chatwoot confirma;
- na primeira varredura, comentário antigo demais (>30 dias) é antigo
  ignorado; recente sem resposta nossa vira backlog “aguardando” e só
  responde no período escolhido por ela ou no botão do backlog;
- a ponte nunca envia nada que a agente não tenha digitado, e nunca toca
  em seguir/postar. Curtir só no fluxo comentário -> DM, se ela deixar
  a opção ligada na tela (comentário da pessoa e a própria resposta).
"""

import base64
import hashlib
import json
import logging
import os
import random
import re
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from collections import deque

from .ai_reply import AiReplyClient, AiReplyError, normalize_ai_provider
from .comment_actions import (
    make_comment_actions, normalize_comment_action_source)
from .status_guard import StatusGuard

COMMENT_MAX_CHARS = 150
STATUS_SOURCE_ID = "tiktok-status"
# O QR segurado por este tempo: cada consulta ao TikSocket pode devolver
# um QR novo e a página ficaria trocando o código na tela, sem tempo de
# escanear. Só troca antes disso se o TikTok disser que expirou, se um
# evento de QR novo chegar ou se pedir outro QR no botão.
QR_CACHE_SECONDS = 90
# Estabilidade da sessao (2026-12-24): apos login, varreduras de
# comentario/video esperam; 429 gera espera crescente; um unico fluxo
# de login por vez; logged_out so para tudo apos confirmacao.
POST_LOGIN_SCAN_PAUSE_SECONDS = 180
RATE_LIMIT_BACKOFF_START_SECONDS = 300
RATE_LIMIT_BACKOFF_MAX_SECONDS = 1800
LOGIN_FLOW_SINGLE_SECONDS = 90
# Proteção de memória (2026-12-31): uma varredura pesada por vez no
# processo inteiro, mesmo com várias contas. DM/SSE/envio não usam
# esta trava: comentário/visto/solicitação esperam ou pulam a rodada.
_HEAVY_SCAN_LOCK = threading.Lock()

_FRIENDLY_ERRORS = {
    "request_pending": "a pessoa ainda não aceitou sua mensagem (só dá para mandar 1 mensagem até ela aceitar)",
    "rate_limited": "o TikTok pediu para esperar um pouco (limite de ritmo)",
    "logged_out": "a sessão do robô caiu — é preciso escanear o QR de novo na página de status",
    "captcha": "o TikTok pediu verificação — veja a página de status da ponte",
    "not_delivered": "o TikTok recusou a mensagem",
    "not_found": "não achei essa conversa/comentário no TikTok (pode ter sido apagado)",
    "changed": "o TikTok mudou a página e o robô quebrou — é preciso atualizar o TikSocket",
    "timeout": "o TikTok demorou demais para responder",
}


class BridgeService:
    def __init__(self, config, store, tiktok, chatwoot):
        self.config = config
        self.store = store
        self.tiktok = tiktok
        self.chatwoot = chatwoot
        self.log = logging.getLogger("ponte")
        self.connection = "desconhecido"
        self.last_error = ""
        self.last_dm_at = None
        self.last_comment_at = None
        self.last_send_at = None
        self.counters = {
            "dm_recebida": 0,
            "comentario_recebido": 0,
            "enviada": 0,
            "erro": 0,
        }
        # Ultimos eventos estilo Portainer: guarda ate 1000 em memoria
        # para o filtro 10/100/1000 da Principal (reiniciar limpa).
        self.recent_lines = deque(maxlen=1000)
        self._message_ledger=[]
        self._ledger_lock=threading.Lock()
        self._ledger_seq=0
        self.last_qr = None
        self.last_prompt = None
        # Último estado/vista do login: serve para não reinjetar QR ou
        # prompt fantasma fora do estado deles e para a página continuar
        # mostrando algo enquanto um envio de código está em andamento.
        self._last_login_state = ""
        self._last_login_view = None
        # Serializa as ações de login (enviar código, pedir QR, tocar em
        # Email): dois toques ao mesmo tempo não podem disputar a tela
        # do TikTok. RLock porque tap_email_option chama login_display.
        self._login_lock = threading.RLock()
        # Foto da tela do TikTok com o código digitado (prova visual do
        # envio): só em memória, expira em 10 min, nunca vai para log
        # nem para disco. O código em si também nunca é registrado.
        self.code_screenshot = None
        self.code_screenshot_at = 0.0
        self._qr_cache = None
        self._qr_cache_at = 0.0
        self._stop = threading.Event()
        self._my_username = None
        self._disconnect_alert_sent = False
        self._outbound_seen = set()
        self._outbound_lock = threading.Lock()
        # Prioridade máxima do envio (2026-12-24): resposta da agente
        # nunca espera atrás de varredura de comentário/vídeo/notificação.
        # Varredura não inicia enquanto há envio ativo; envio não espera
        # varredura já em andamento aqui na ponte (quem serializa a tela
        # é o TikSocket, com a mesma prioridade no patch 0005).
        self._send_priority = threading.Condition()
        self._sends_active = 0
        self._scan_pause_until = 0.0
        self._scan_backoff_until = 0.0
        self._rate_limit_backoff = RATE_LIMIT_BACKOFF_START_SECONDS
        self._login_flow_started_at = 0.0
        self._confirming_logged_out = False
        self._scan_pause_logged = False
        self._comments_bootstrapped = (
            self.store.get_state("comments_bootstrapped") == "1"
        )
        # Acorda a varredura de comentários na hora em que ela liga a
        # automática no painel, sem esperar o próximo ciclo/reiniciar.
        self._comment_wake = threading.Event()
        # Rodada de automática de comentários: no máximo 10 envios por
        # varredura/ingestão, resto fica aguardando visível.
        self._comment_auto_round_left = 10
        self._comment_auto_round_limit = 10
        # Leitura de comentários em segundo plano (2026-12-29): abrir
        # a aba nunca espera o TikTok; mostra o banquinho e a leitura
        # confere o TikTok Studio, com nova tentativa espaçada.
        self._comment_read_lock = threading.Lock()
        self._comment_read_thread = None
        self._comment_reading = False
        self._comment_read_error = ""
        self._comment_read_last_ok_at = 0.0
        self._comment_read_next_retry_at = 0.0
        self._comment_read_failures = 0
        self._comment_retry_pause_seconds = 5.0
        # Progresso visível da varredura (2026-12-29): a aba mostra
        # quantos vídeos já foram conferidos e quantos comentários
        # apareceram, em vez de só "lendo em segundo plano" com os
        # filtros zerados. O resumo da última leitura fica no
        # banquinho: atualizar a página (ou reiniciar a ponte) não
        # apaga o que já foi achado nem o resultado.
        self._comment_progress = self._load_comment_progress()
        self._comment_force_pending = False
        self._comment_batch_pause_seconds = 3.0
        self._comment_resource_paused_until = 0.0
        self._comment_resource_pause_reason = ""
        try:
            self._comment_resource_paused_until = float(
                self.store.get_state(
                    "comments_resource_paused_until") or 0)
        except (TypeError, ValueError):
            self._comment_resource_paused_until = 0.0
        self._comment_resource_pause_reason = (
            self.store.get_state("comments_resource_pause_reason")
            or "")
        # Solicitações de mensagem: vigia leve aceita todas (inclusive
        # as já paradas) para a DM cair no ATTO. Falha por conversa
        # entra em descanso para não martelar a mesma solicitação.
        self._requests_wake = threading.Event()
        self._requests_failed_until = {}
        self._requests_last_error = ""
        self._requests_limit_per_round = 3
        self._requests_pause_seconds = 5.0
        self._requests_unavailable_until = 0.0
        # Recuperação offline (2026-12-29): último sinal de vida no
        # banquinho. Ao religar, o que chegou desde então (margem de
        # 5 min, teto de 7 dias) entra como novo mesmo com mais de
        # 24 h — PC desligado à noite não perde DM. Anterior a isso
        # continua antigo segurado pela fronteira. O corte é o desta
        # subida; depois da primeira sincronização boa ele fecha.
        self._last_online_touch_at = 0.0
        self._offline_cutoff = None
        self._catchup_pending = False
        try:
            _prev_online = float(
                self.store.get_state("last_online_at") or 0)
        except (TypeError, ValueError):
            _prev_online = 0.0
        if _prev_online > 0:
            _now = time.time()
            self._offline_cutoff = max(
                _now - self.CATCHUP_MAX_SECONDS,
                _prev_online - self.CATCHUP_MARGIN_SECONDS)
            self._catchup_pending = True
        # Reenvio seguro: espera crescente entre rodadas da fila.
        self._send_retry_delays = (60.0, 300.0, 900.0, 1800.0, 3600.0)
        self._send_retry_max_rounds = len(self._send_retry_delays)
        # Trava de status real: "Conectado" só após leitura autenticada
        # recente; logged_out para consultas e avisa uma vez (ordem da
        # Gleice, 2026-12-24). Aviso único vai para a equipe no Chatwoot.
        self.guard = StatusGuard(alert=lambda _msg: self._disconnect_alert())
        try:
            self.guard.log_volume(
                os.path.ismount(getattr(config, "data_dir", "/data") or "/data"),
                process="ponte",
            )
        except Exception:  # noqa: BLE001 - registro nunca derruba a ponte
            pass
        self._block_words = [
            word.strip().lower()
            for word in (config.comment_block_words or "").split(",")
            if word.strip()
        ]
        # Caixinha unificada: pop-ups alimentados pela MESMA escuta SSE
        # da ponte (sem segundo listener/robô) e trava anti-duplicação
        # dos envios feitos pelo painel.
        self._caixinha_lock = threading.Lock()
        self._caixinha_seq = 0
        self._caixinha_items = []
        self._caixinha_seen = set()
        self._caixinha_send_seen = set()
        # Automática de espera: um temporizador por conversa, cancelado
        # se houver resposta humana antes do prazo. Não é uma vez por
        # conversa: novo episódio sem resposta pode disparar de novo,
        # respeitando o intervalo anti-rajada.
        self._auto_lock = threading.Lock()
        self._auto_timers = {}
        self._auto_generation = {}
        self._auto_last_text = {}
        self._auto_last_message_at = {}
        self._auto_next_slot = 0.0
        # Anti-replay/flood: resync coalescido e varredura de
        # aguardando espaçada; leitura longa nunca disputa com envio.
        self._resync_lock = threading.Lock()
        self._last_resync_at = 0.0
        self._resync_failures = 0
        self._resync_next_at = 0.0
        self._last_backlog_scan_at = 0.0
        self._send_retry_delay = 8.0
        # Confirmação de entrega: envio registrado por client_id; o eco
        # from_me do TikTok (bolha na conversa) confirma e a ponte avisa
        # o ATTO (PATCH delivered + source_id) antes do prazo de 60 s
        # dele. Incerto nunca repete: espera o eco, sem duplicar.
        self._echo_lock = threading.Lock()
        self._patch_lock = threading.Lock()
        # Visto fase 1: uma marcação por vez, para duas respostas
        # dela ao mesmo tempo não mandarem PATCH read duplicado.
        self._read_patch_lock = threading.Lock()
        # Visto fase 2 (silencioso): vigia leve só nas conversas com
        # saída aguardando visto, com descanso por conversa depois de
        # conferir sem indicador, para não reabrir a mesma conversa
        # toda hora pesando na sessão.
        self._seen_watch_last_at = 0.0
        self._seen_checked_until = {}
        self._seen_watch_interval = 3600.0
        self._seen_watch_limit = 1
        self._seen_check_cooldown = 1800.0
        # Entrega por conversa serializada: SSE, resync e aceite de
        # solicitação concorrentes não criam bolha fora de ordem.
        self._dm_chat_locks = {}
        self._dm_chat_locks_guard = threading.Lock()
        self._echo_pending = {}
        self._echo_confirm_wait = 8.0
        self._echo_ttl = 600.0
        # A tela manda: pendente salvo retoma mesmo com
        # AUTO_MESSAGE_ENABLED=false no .env/stack. Se a automática
        # estiver desligada na tela, _schedule_auto_message recusa.
        self._restore_auto_timers()

    # -- cadastro da caixa (endpoint /register-inbox) --------------------

    # -- botão ligar/desligar o robô (painel) ---------------------------
    # Desligar NÃO faz logout, NÃO apaga sessão/volume/IDs: só para a
    # ponte de consultar/escutar/enviar. Ligar retoma com a sessão
    # guardada e sincroniza o que chegou enquanto estava desligado.
    def robot_enabled(self):
        store = getattr(self, "store", None)
        if store is None:
            return True
        return store.get_state("robot_enabled") != "0"

    # -- modo leve: leituras pesadas em fundo -------------------------
    # DM/SSE/envio são prioridade. Comentários Studio, visto e
    # solicitações abrem página do TikTok: no modo leve (padrão)
    # ficam pausados em fundo até ela ligar no painel. Botão manual
    # de atualizar comentários continua fazendo uma leitura só.
    def heavy_reads_enabled(self):
        stored = self.store.get_state("heavy_reads_enabled")
        if stored is not None:
            return stored == "1"
        return not bool(getattr(self.config, "light_mode", True))

    def set_heavy_reads_enabled(self, enabled):
        enabled = bool(enabled)
        self.store.set_state("heavy_reads_enabled", "1" if enabled else "0")
        self._comment_wake.set()
        self._requests_wake.set()
        self.note(
            "Leituras pesadas ligadas no painel (comentários, visto e "
            "solicitações espaçados); DMs continuam prioridade"
            if enabled else
            "Modo leve: leituras pesadas pausadas em fundo; "
            "DMs continuam normais")
        return {"ok": True, "heavy_reads_enabled": enabled}

    def light_status(self):
        return {
            "light_mode": bool(getattr(self.config, "light_mode", True)),
            "heavy_reads_enabled": self.heavy_reads_enabled(),
            "dm_watchdog_seconds": 300,
            "comment_poll_seconds": max(3600, int(getattr(
                self.config, "comment_poll_seconds", 3600) or 3600)),
            "requests_interval_seconds": 1800,
            "seen_watch_seconds": 3600,
            "cpu_limit": "0,75 CPU",
            "memory_limit": "1,5 GB",
        }

    def set_robot_enabled(self, enabled):
        enabled = bool(enabled)
        was = self.robot_enabled()
        self.store.set_state("robot_enabled", "1" if enabled else "0")
        if enabled and not was:
            self.note("Robô ligado no painel: retomando com a sessão "
                      "guardada (sem QR novo se a sessão estiver viva)")
            def _resume():
                # Ligar de novo religa listener/página pausados e
                # prova com leitura autenticada.
                result = self.reload_session(manual=True)
                if result.get("probe_ok"):
                    self.resync(force=True)
            threading.Thread(target=_resume, name="robo-ligar",
                             daemon=True).start()
        elif not enabled and was:
            self._cancel_all_auto_messages()
            try:
                pause = getattr(self.tiktok, "pause_session", None)
                if pause is not None:
                    pause()
            except Exception as exc:  # noqa: BLE001
                self.note(f"Não consegui fechar a página escondida: {exc}")
            self.note("Robô desligado no painel: escuta, varredura, "
                      "automática e envios parados; sessão guardada, "
                      "nada foi apagado")
        return {"ok": True, "robot_enabled": enabled}

    def effective_inbox_identifier(self):
        """Identifier da caixa a usar agora: env primeiro, senão o cadastro
        feito pelo endpoint. String vazia quando não há caixa nenhuma."""
        if self.config.chatwoot_inbox_identifier:
            return self.config.chatwoot_inbox_identifier
        registered = self.store.registered_inbox()
        return (registered or {}).get("identifier") or ""

    def effective_webhook_secrets(self):
        """Secrets aceitos: env e cadastro da caixa, sem duplicar.

        Caixa API assina com channel.secret ("Segredo do Webhook"), não
        com hmac_token (identidade). Aceitar os dois registros evita 401
        quando .env ficou velho mas o cadastro automático está certo.
        """
        secrets=[]
        registered=self.store.registered_inbox() or {}
        for value in (self.config.chatwoot_webhook_secret, registered.get("secret")):
            value=str(value or "").strip()
            if value and value not in secrets: secrets.append(value)
        return secrets

    def effective_webhook_secret(self):
        secrets=self.effective_webhook_secrets()
        return secrets[0] if secrets else ""

    def has_inbox(self):
        return bool(self.effective_inbox_identifier())

    @property
    def comment_actions(self):
        """Adaptador robô × API oficial (mesmo painel/macro)."""
        source = self.store.get_state("comment_action_source")
        if source is None:
            source = getattr(self.config, "comment_action_source", "robo")
        return make_comment_actions(source, self.tiktok, self.config)

    def register_inbox(self, identifier, secret, webhook_url=None, inbox_name=None):
        """Grava o cadastro vindo do Chatwoot (POST /register-inbox)."""
        self.store.save_registered_inbox(identifier, secret, webhook_url, inbox_name)
        label = inbox_name or identifier
        self.note(f"Caixa cadastrada pelo Chatwoot: {label} (identifier {identifier})")

    # -- Caixinha unificada (painel visual da própria ponte) -------------

    def caixinha_settings(self):
        """Configurações do painel: tela manda, env é só o padrão."""
        enter = self.store.get_state("caixinha_enter_to_send")
        auto_enabled = self.store.get_state("auto_message_enabled")
        auto_text = self.store.get_state("auto_message_text")
        delay = self.store.get_state("auto_message_delay_minutes")
        cooldown = self.store.get_state("auto_message_cooldown_minutes")
        mode = self.store.get_state("auto_message_mode")
        comment_auto_enabled = self.store.get_state("comment_auto_enabled")
        comment_keywords = self.store.get_state("comment_auto_keywords")
        comment_text = self.store.get_state("comment_auto_text")
        comment_mode = self.store.get_state("comment_auto_mode")
        comment_dm_text = self.store.get_state("comment_dm_text")
        comment_dm_notice_text = self.store.get_state(
            "comment_dm_notice_text")
        comment_dm_fallback = self.store.get_state("comment_dm_fallback")
        comment_like = self.store.get_state("comment_like_enabled")
        comment_period = self.store.get_state("comment_auto_period_days")
        comment_atto_filter = self.store.get_state("comment_atto_filter")
        ai_provider = self.store.get_state("comment_ai_provider")
        ai_model = self.store.get_state("comment_ai_model")
        ai_base_url = self.store.get_state("comment_ai_base_url")
        accept_requests = self.store.get_state("accept_message_requests")
        macro = {key: self.store.get_state(key) for key in (
            "comment_macro_enabled", "comment_macro_reply",
            "comment_macro_dm", "comment_macro_like",
            "comment_macro_limit", "comment_macro_pause_seconds")}
        stored = {key: self.store.get_state(key) for key in (
            "auto_trigger_type", "auto_trigger_keywords",
            "auto_trigger_regex", "comment_trigger_type",
            "comment_trigger_regex", "auto_expire_minutes",
            "auto_debounce_seconds", "auto_typing_delay_ms",
            "auto_unknown_text", "auto_finish_keywords",
            "auto_listening_from_me", "auto_stop_bot_from_me",
            "auto_keep_open", "auto_ignore_list")}
        def _num(value, fallback):
            try:
                return float(value)
            except (TypeError, ValueError):
                return float(fallback)
        text = (
            str(getattr(self.config, "auto_message_text", "") or "")
            if auto_text is None else auto_text
        )
        from .config import (
            normalize_auto_message_mode, parse_auto_message_texts,
            parse_keywords)
        texts = parse_auto_message_texts(text)
        keywords = parse_keywords(
            ",".join(getattr(self.config, "comment_auto_keywords", []) or [])
            if comment_keywords is None else comment_keywords)
        comment_texts = parse_auto_message_texts(
            str(getattr(self.config, "comment_auto_text", "") or "")
            if comment_text is None else comment_text)
        comment_dm_texts = parse_auto_message_texts(
            str(getattr(self.config, "comment_dm_text", "") or "")
            if comment_dm_text is None else comment_dm_text)
        comment_dm_notice_texts = parse_auto_message_texts(
            str(getattr(self.config, "comment_dm_notice_text", "") or "")
            if comment_dm_notice_text is None else comment_dm_notice_text)
        from .triggers import normalize_trigger_type, parse_ignore_list
        def _flag(key, attr, default):
            if stored[key] is None:
                return bool(getattr(self.config, attr, default))
            return stored[key] == "1"
        def _list(key, attr):
            if stored[key] is None:
                return list(getattr(self.config, attr, []) or [])
            return parse_keywords(stored[key])
        trigger_keywords = _list(
            "auto_trigger_keywords", "auto_trigger_keywords")
        finish_keywords = _list(
            "auto_finish_keywords", "auto_finish_keywords")
        unknown_texts = parse_auto_message_texts(
            str(getattr(self.config, "auto_unknown_text", "") or "")
            if stored["auto_unknown_text"] is None
            else stored["auto_unknown_text"])
        ignore_list = (
            list(getattr(self.config, "auto_ignore_list", []) or [])
            if stored["auto_ignore_list"] is None
            else parse_ignore_list(stored["auto_ignore_list"]))
        # Exemplos editáveis (pedido dela, 2026-12-26): campo vazio e
        # nunca salvo mostra exemplo pré-preenchido na tela para ela
        # ver/editar. Exemplo é SÓ exibição: o efetivo continua vazio
        # e nada dispara até ela salvar na tela. Salvou (mesmo
        # apagando), o marcador impede o exemplo de ressuscitar.
        from .config import (
            DEFAULT_AUTO_MESSAGE_TEXTS, DEFAULT_AUTO_UNKNOWN_TEXTS,
            DEFAULT_COMMENT_AUTO_KEYWORDS, DEFAULT_COMMENT_AUTO_TEXTS,
            DEFAULT_COMMENT_DM_NOTICE_TEXTS, DEFAULT_COMMENT_DM_TEXTS,
            normalize_comment_auto_mode, normalize_comment_atto_filter,
            normalize_comment_dm_fallback)
        def _display(effective, examples, marker):
            if effective:
                return list(effective)
            if self.store.get_state(marker) == "1":
                return []
            return list(examples)
        dm_display = _display(
            texts, DEFAULT_AUTO_MESSAGE_TEXTS, "auto_example_dm_saved")
        comment_keywords_display = _display(
            keywords, DEFAULT_COMMENT_AUTO_KEYWORDS,
            "auto_example_comment_keywords_saved")
        comment_display = _display(
            comment_texts, DEFAULT_COMMENT_AUTO_TEXTS,
            "auto_example_comment_saved")
        comment_dm_display = _display(
            comment_dm_texts, DEFAULT_COMMENT_DM_TEXTS,
            "auto_example_comment_dm_saved")
        comment_dm_notice_display = _display(
            comment_dm_notice_texts, DEFAULT_COMMENT_DM_NOTICE_TEXTS,
            "auto_example_comment_dm_notice_saved")
        unknown_display = _display(
            unknown_texts, DEFAULT_AUTO_UNKNOWN_TEXTS,
            "auto_example_unknown_saved")
        return {
            "enter_to_send": (
                bool(getattr(self.config, "caixinha_enter_to_send", True))
                if enter is None else enter == "1"
            ),
            # Tela manda: escolha salva vence AUTO_MESSAGE_ENABLED
            # do .env/stack (false lá não trava mais). O ambiente é
            # só o estado inicial, antes da primeira escolha na tela.
            "auto_message_enabled": (
                bool(getattr(self.config, "auto_message_enabled", False))
                if auto_enabled is None else auto_enabled == "1"
            ),
            "auto_message_text": "\n".join(texts),
            "auto_message_texts": texts,
            "auto_message_display_text": "\n".join(dm_display),
            "auto_message_delay_minutes": _num(
                delay, getattr(self.config, "auto_message_delay_minutes", 5)),
            "auto_message_cooldown_minutes": _num(
                cooldown, getattr(self.config, "auto_message_cooldown_minutes", 60)),
            "auto_message_mode": normalize_auto_message_mode(
                getattr(self.config, "auto_message_mode", "cada_mensagem")
                if mode is None else mode),
            "auto_message_pending_count": len(self._auto_timers),
            # Ligar no painel liga a varredura de verdade (2026-12-28):
            # COMMENTS_ENABLED=false no ambiente não trava mais.
            "comment_auto_enabled": (
                bool(getattr(self.config, "comment_auto_enabled", False))
                if comment_auto_enabled is None
                else comment_auto_enabled == "1"),
            "comment_auto_keywords": keywords,
            "comment_auto_keywords_text": "\n".join(keywords),
            "comment_auto_keywords_display_text": "\n".join(
                comment_keywords_display),
            "comment_auto_text": "\n".join(comment_texts),
            "comment_auto_texts": comment_texts,
            "comment_auto_display_text": "\n".join(comment_display),
            # Modo comentário -> DM: padrão "comentario" preserva o
            # comportamento atual; "dm" abre o DM pelo @ e só avisa
            # no comentário depois do DM confirmado.
            "comment_auto_mode": normalize_comment_auto_mode(
                getattr(self.config, "comment_auto_mode", "comentario")
                if comment_mode is None else comment_mode),
            "comment_dm_text": "\n".join(comment_dm_texts),
            "comment_dm_texts": comment_dm_texts,
            "comment_dm_display_text": "\n".join(comment_dm_display),
            "comment_dm_notice_text": "\n".join(comment_dm_notice_texts),
            "comment_dm_notice_texts": comment_dm_notice_texts,
            "comment_dm_notice_display_text": "\n".join(
                comment_dm_notice_display),
            "comment_dm_fallback": normalize_comment_dm_fallback(
                getattr(self.config, "comment_dm_fallback", "nenhum")
                if comment_dm_fallback is None else comment_dm_fallback),
            "comment_like_enabled": (
                bool(getattr(self.config, "comment_like_enabled", True))
                if comment_like is None else comment_like == "1"),
            # Macro responder+DM+curtir: nasce DESLIGADA, só liga
            # por escolha dela no painel.
            "comment_macro_enabled": macro["comment_macro_enabled"] == "1",
            "comment_macro_reply": macro["comment_macro_reply"] != "0",
            "comment_macro_dm": macro["comment_macro_dm"] != "0",
            "comment_macro_like": macro["comment_macro_like"] != "0",
            "comment_macro_limit": max(1, min(20, int(_num(
                macro["comment_macro_limit"], 5)))),
            "comment_macro_pause_seconds": max(0, min(3600, int(_num(
                macro["comment_macro_pause_seconds"], 30)))),
            "comment_action_source": normalize_comment_action_source(
                self.store.get_state("comment_action_source")
                or getattr(self.config, "comment_action_source", "robo")),
            # Aceitar solicitações de mensagem: nasce ligado (pedido
            # dela); a tela manda e pode desligar.
            "accept_message_requests": (
                bool(getattr(self.config, "accept_message_requests", True))
                if accept_requests is None else accept_requests == "1"),
            # 501 do TikSocket real: aceitar solicitação não está
            # disponível nesta versão/conta — a tela avisa em vez de
            # fingir que aceitou.
            "requests_unavailable": (
                self.store.get_state("requests_unavailable") or ""),
            # Período ao ligar: 0 = só daqui para frente (padrão seguro,
            # nada de backlog sozinho), 1/7/30 = pegar sem resposta
            # nossa dentro do período, em rodadas com limite.
            # Nenhum período padrão na primeira vez: None = ela ainda
            # não escolheu; ligar sem marcar é recusado na tela.
            "comment_auto_period_days": self._normalize_comment_period(
                getattr(self.config, "comment_auto_period_days", None)
                if comment_period is None else comment_period),
            # Comentários no ATTO: escolha separada da automática.
            # None = ainda não escolheu; não envia e a tela pergunta
            # sem padrão escondido. Escolha salva vence o .env.
            "comment_atto_filter": normalize_comment_atto_filter(
                getattr(self.config, "comment_atto_filter", None)
                if comment_atto_filter is None else comment_atto_filter),
            # IA só sugere: provedor/modelo aparecem, chave nunca.
            "comment_ai_provider": normalize_ai_provider(
                getattr(self.config, "comment_ai_provider", "openrouter")
                if ai_provider is None else ai_provider),
            "comment_ai_model": (
                str(getattr(self.config, "comment_ai_model", "") or "")
                if ai_model is None else str(ai_model or "")),
            "comment_ai_base_url": (
                str(getattr(self.config, "comment_ai_base_url", "") or "")
                if ai_base_url is None else str(ai_base_url or "")),
            "comment_ai_key_configured": bool(
                self.store.get_ai_api_key()
                or getattr(self.config, "comment_ai_api_key", "")),
            "comments_enabled": self.comments_enabled,
            "comment_auto_enabled_panel": self._comment_auto_panel_enabled(),
            "robot_enabled": self.robot_enabled(),
            **self.light_status(),
            # Gatilhos + tempo/filtros (DM e comentários).
            "auto_trigger_type": normalize_trigger_type(
                getattr(self.config, "auto_trigger_type", "todas")
                if stored["auto_trigger_type"] is None
                else stored["auto_trigger_type"]),
            "auto_trigger_keywords": trigger_keywords,
            "auto_trigger_keywords_text": "\n".join(trigger_keywords),
            "auto_trigger_regex": (
                str(getattr(self.config, "auto_trigger_regex", "") or "")
                if stored["auto_trigger_regex"] is None
                else stored["auto_trigger_regex"]),
            "comment_trigger_type": normalize_trigger_type(
                getattr(self.config, "comment_trigger_type", "contem")
                if stored["comment_trigger_type"] is None
                else stored["comment_trigger_type"], default="contem"),
            "comment_trigger_regex": (
                str(getattr(self.config, "comment_trigger_regex", "") or "")
                if stored["comment_trigger_regex"] is None
                else stored["comment_trigger_regex"]),
            "auto_expire_minutes": _num(
                stored["auto_expire_minutes"],
                getattr(self.config, "auto_expire_minutes", 0)),
            "auto_debounce_seconds": _num(
                stored["auto_debounce_seconds"],
                getattr(self.config, "auto_debounce_seconds", 0)),
            "auto_typing_delay_ms": _num(
                stored["auto_typing_delay_ms"],
                getattr(self.config, "auto_typing_delay_ms", 0)),
            "auto_unknown_text": "\n".join(unknown_texts),
            "auto_unknown_texts": unknown_texts,
            "auto_unknown_display_text": "\n".join(unknown_display),
            "auto_finish_keywords": finish_keywords,
            "auto_finish_keywords_text": "\n".join(finish_keywords),
            "auto_listening_from_me": _flag(
                "auto_listening_from_me", "auto_listening_from_me", False),
            "auto_stop_bot_from_me": _flag(
                "auto_stop_bot_from_me", "auto_stop_bot_from_me", True),
            "auto_keep_open": _flag(
                "auto_keep_open", "auto_keep_open", True),
            "auto_ignore_list": ignore_list,
            "auto_ignore_list_text": "\n".join(ignore_list),
            # Multi-contas: lista de TODAS as contas (gerenciador),
            # cada uma separada; a escolhida no painel é esta.
            "accounts": (self.account_manager.accounts()
                         if getattr(self, "account_manager", None)
                         else self.store.list_accounts()
                         if hasattr(self.store, "list_accounts") else []),
            "account_id": getattr(self, "account_id", None),
            "max_accounts": int(
                getattr(self.config, "max_accounts", 3) or 0),
            "account_name": getattr(self, "account_name", ""),
        }

    def create_prepared_account(self, name, username=""):
        """Multi-contas: prepara conta separada, desligada, sem login.

        Não inicia worker, não lê QR, não copia caixa/secret/config da
        conta atual e não muda quem está atendendo hoje.
        """
        account = self.store.create_prepared_account(name, username)
        self.note(
            f"Conta preparada e desligada: {account['name']} "
            f"(sessão {account['session_name']}); conta atual intacta")
        return account

    def update_caixinha_settings(self, enter_to_send, auto_enabled, auto_text,
                                 auto_delay_minutes=None,
                                 auto_cooldown_minutes=None,
                                 auto_mode=None,
                                 comment_auto_enabled=None,
                                 comment_auto_keywords=None,
                                 comment_auto_text=None,
                                 **trigger_options):
        from .config import (
            normalize_auto_message_mode, parse_auto_message_texts,
            parse_keywords)
        current = self.caixinha_settings()
        texts = parse_auto_message_texts(auto_text)
        mode = normalize_auto_message_mode(
            current["auto_message_mode"] if auto_mode is None else auto_mode)
        comment_enabled = (
            current["comment_auto_enabled"]
            if comment_auto_enabled is None else bool(comment_auto_enabled))
        keywords = parse_keywords(
            current["comment_auto_keywords_text"]
            if comment_auto_keywords is None else comment_auto_keywords)
        comment_texts = parse_auto_message_texts(
            current["comment_auto_text"]
            if comment_auto_text is None else comment_auto_text)
        from .config import (
            normalize_comment_auto_mode, normalize_comment_atto_filter,
            normalize_comment_dm_fallback)
        comment_atto_filter = normalize_comment_atto_filter(
            current["comment_atto_filter"]
            if trigger_options.get("comment_atto_filter") is None
            else trigger_options["comment_atto_filter"])
        comment_mode = normalize_comment_auto_mode(
            current["comment_auto_mode"]
            if trigger_options.get("comment_auto_mode") is None
            else trigger_options["comment_auto_mode"])
        comment_dm_texts = parse_auto_message_texts(
            current["comment_dm_text"]
            if trigger_options.get("comment_dm_text") is None
            else trigger_options["comment_dm_text"])
        comment_dm_notice_texts = parse_auto_message_texts(
            current["comment_dm_notice_text"]
            if trigger_options.get("comment_dm_notice_text") is None
            else trigger_options["comment_dm_notice_text"])
        comment_dm_fallback = normalize_comment_dm_fallback(
            current["comment_dm_fallback"]
            if trigger_options.get("comment_dm_fallback") is None
            else trigger_options["comment_dm_fallback"])
        comment_like = (
            current["comment_like_enabled"]
            if trigger_options.get("comment_like_enabled") is None
            else bool(trigger_options["comment_like_enabled"]))
        accept_requests = (
            current["accept_message_requests"]
            if trigger_options.get("accept_message_requests") is None
            else bool(trigger_options["accept_message_requests"]))
        def _macro_flag(name):
            value = trigger_options.get(name)
            return current[name] if value is None else bool(value)
        macro_enabled = _macro_flag("comment_macro_enabled")
        macro_reply = _macro_flag("comment_macro_reply")
        macro_dm = _macro_flag("comment_macro_dm")
        macro_like = _macro_flag("comment_macro_like")
        try:
            macro_limit = int(float(
                current["comment_macro_limit"]
                if trigger_options.get("comment_macro_limit") is None
                else trigger_options["comment_macro_limit"]))
            macro_pause = int(float(
                current["comment_macro_pause_seconds"]
                if trigger_options.get("comment_macro_pause_seconds") is None
                else trigger_options["comment_macro_pause_seconds"]))
        except (TypeError, ValueError):
            raise ValueError("limite/pausa da macro deve ser número")
        if not (1 <= macro_limit <= 20):
            raise ValueError("limite da macro: entre 1 e 20 por rodada")
        if not (0 <= macro_pause <= 3600):
            raise ValueError("pausa da macro: entre 0 e 3600 segundos")
        if macro_enabled and not (macro_reply or macro_dm or macro_like):
            raise ValueError(
                "marque ao menos um passo da macro: responder, "
                "chamar no DM ou curtir")
        comment_period = self._normalize_comment_period(
            current["comment_auto_period_days"]
            if trigger_options.get("comment_auto_period_days") is None
            else trigger_options["comment_auto_period_days"])
        # Gatilhos/tempo/filtros: campo ausente mantém o atual.
        from .triggers import (
            normalize_trigger_type, parse_ignore_list, validate_regex)
        def _opt(name):
            value = trigger_options.get(name)
            return current[name] if value is None else value
        trigger_type = normalize_trigger_type(_opt("auto_trigger_type"))
        trigger_keywords = parse_keywords(
            current["auto_trigger_keywords_text"]
            if trigger_options.get("auto_trigger_keywords") is None
            else trigger_options["auto_trigger_keywords"])
        trigger_regex = str(_opt("auto_trigger_regex") or "").strip()
        comment_trigger_type = normalize_trigger_type(
            _opt("comment_trigger_type"), default="contem")
        comment_trigger_regex = str(
            _opt("comment_trigger_regex") or "").strip()
        unknown_texts = parse_auto_message_texts(
            current["auto_unknown_text"]
            if trigger_options.get("auto_unknown_text") is None
            else trigger_options["auto_unknown_text"])
        finish_keywords = parse_keywords(
            current["auto_finish_keywords_text"]
            if trigger_options.get("auto_finish_keywords") is None
            else trigger_options["auto_finish_keywords"])
        ignore_list = parse_ignore_list(
            current["auto_ignore_list_text"]
            if trigger_options.get("auto_ignore_list") is None
            else trigger_options["auto_ignore_list"])
        flags = {}
        for name in ("auto_listening_from_me", "auto_stop_bot_from_me",
                     "auto_keep_open"):
            value = trigger_options.get(name)
            flags[name] = current[name] if value is None else bool(value)
        for text in (texts + comment_texts + unknown_texts
                     + comment_dm_notice_texts):
            if len(text) > COMMENT_MAX_CHARS:
                raise ValueError(
                    f"uma versão da mensagem automática tem {len(text)} "
                    f"caracteres; o máximo é {COMMENT_MAX_CHARS} por versão "
                    "(só texto, uma versão por linha)"
                )
        for text in comment_dm_texts:
            if len(text) > 1000:
                raise ValueError(
                    f"uma versão do DM dos comentários tem {len(text)} "
                    "caracteres; o máximo é 1000 por versão (o link "
                    "pode ir junto, mas resuma o resto)")
        if auto_enabled and not texts:
            raise ValueError("escreva ao menos uma versão antes de ligar")
        if (auto_enabled and trigger_type not in ("todas", "regex")
                and not trigger_keywords):
            raise ValueError(
                "escreva ao menos uma palavra-chave para o gatilho do DM")
        if trigger_type == "regex":
            validate_regex(trigger_regex)
        if comment_trigger_type == "regex":
            validate_regex(comment_trigger_regex)
        if (comment_enabled
                and comment_trigger_type not in ("todas", "regex")
                and not keywords):
            raise ValueError(
                "escreva ao menos uma palavra-chave para a automática "
                "de comentários")
        if comment_enabled and comment_period is None:
            raise ValueError(
                "escolha de qual tempo pegar os comentários: últimas "
                "24 horas, últimos 7 dias, últimos 30 dias ou só daqui "
                "para frente — sem marcar, a automática não liga, para "
                "não responder comentário antigo sem querer")
        if macro_enabled and comment_period is None:
            raise ValueError(
                "escolha de qual tempo pegar os comentários para a "
                "macro: últimas 24 horas, últimos 7 dias, últimos "
                "30 dias ou só daqui para frente")
        if macro_enabled and macro_reply and not comment_texts:
            raise ValueError(
                "escreva ao menos uma resposta para a macro")
        if macro_enabled and macro_dm and not comment_dm_texts:
            raise ValueError(
                "escreva ao menos uma versão da mensagem do DM "
                "para a macro")
        if comment_enabled and comment_mode == "comentario" \
                and not comment_texts:
            raise ValueError(
                "escreva ao menos uma resposta para a automática "
                "de comentários")
        if comment_enabled and comment_mode == "dm":
            if not comment_dm_texts:
                raise ValueError(
                    "escreva ao menos uma versão da mensagem que vai "
                    "no DM da pessoa que comentou")
            if not comment_dm_notice_texts:
                raise ValueError(
                    "escreva ao menos uma versão do aviso no "
                    "comentário (ele só sai depois do DM enviado)")
            if comment_dm_fallback == "comentario_whatsapp" \
                    and not comment_texts:
                raise ValueError(
                    "para o plano B no comentário, escreva ao menos "
                    "uma resposta chamando para o WhatsApp")
        try:
            delay = float(current["auto_message_delay_minutes"]
                          if auto_delay_minutes is None else auto_delay_minutes)
            cooldown = float(current["auto_message_cooldown_minutes"]
                             if auto_cooldown_minutes is None else auto_cooldown_minutes)
            expire = float(_opt("auto_expire_minutes"))
            debounce = float(_opt("auto_debounce_seconds"))
            typing_ms = float(_opt("auto_typing_delay_ms"))
        except (TypeError, ValueError):
            raise ValueError("tempo da automática deve ser número")
        if not (0 < delay <= 1440):
            raise ValueError("espera da automática deve ficar entre 0 e 1440 minutos")
        if not (0 <= cooldown <= 10080):
            raise ValueError("intervalo anti-rajada deve ficar entre 0 e 10080 minutos")
        if not (0 <= expire <= 10080):
            raise ValueError("expiração da sessão deve ficar entre 0 e 10080 minutos (0 = nunca)")
        if not (0 <= debounce <= 3600):
            raise ValueError("tempo de espera para juntar mensagens deve ficar entre 0 e 3600 segundos")
        if not (0 <= typing_ms <= 10000):
            raise ValueError("atraso de digitação deve ficar entre 0 e 10000 milissegundos")
        self.store.set_state("caixinha_enter_to_send", "1" if enter_to_send else "0")
        self.store.set_state("auto_message_enabled", "1" if auto_enabled else "0")
        self.store.set_state("auto_message_text", "\n".join(texts))
        self.store.set_state("auto_message_delay_minutes", str(delay))
        self.store.set_state("auto_message_cooldown_minutes", str(cooldown))
        self.store.set_state("auto_message_mode", mode)
        self.store.set_state(
            "comment_auto_enabled", "1" if comment_enabled else "0")
        self.store.set_state("comment_auto_keywords", "\n".join(keywords))
        self.store.set_state("comment_auto_text", "\n".join(comment_texts))
        self.store.set_state("comment_auto_mode", comment_mode)
        self.store.set_state(
            "comment_dm_text", "\n".join(comment_dm_texts))
        self.store.set_state(
            "comment_dm_notice_text", "\n".join(comment_dm_notice_texts))
        self.store.set_state("comment_dm_fallback", comment_dm_fallback)
        self.store.set_state(
            "comment_like_enabled", "1" if comment_like else "0")
        for _key, _value in (
                ("comment_macro_enabled", macro_enabled),
                ("comment_macro_reply", macro_reply),
                ("comment_macro_dm", macro_dm),
                ("comment_macro_like", macro_like)):
            self.store.set_state(_key, "1" if _value else "0")
        self.store.set_state("comment_macro_limit", str(macro_limit))
        self.store.set_state(
            "comment_macro_pause_seconds", str(macro_pause))
        if trigger_options.get("comment_action_source") is not None:
            self.store.set_state(
                "comment_action_source",
                normalize_comment_action_source(
                    trigger_options["comment_action_source"]))
        self.store.set_state(
            "accept_message_requests", "1" if accept_requests else "0")
        # Ela ligou algo que precisa ler comentários/solicitações:
        # isso é o "ligar" das leituras pesadas, bem espaçadas.
        if (comment_enabled or macro_enabled or accept_requests
                or comment_atto_filter not in (None, "nao_enviar")):
            self.store.set_state("heavy_reads_enabled", "1")
        if comment_atto_filter is not None:
            self.store.set_state("comment_atto_filter", comment_atto_filter)
        if trigger_options.get("comment_ai_provider") is not None:
            self.store.set_state(
                "comment_ai_provider", normalize_ai_provider(
                    trigger_options["comment_ai_provider"]))
        if trigger_options.get("comment_ai_model") is not None:
            self.store.set_state(
                "comment_ai_model", str(
                    trigger_options["comment_ai_model"] or "").strip())
        if trigger_options.get("comment_ai_base_url") is not None:
            self.store.set_state(
                "comment_ai_base_url", str(
                    trigger_options["comment_ai_base_url"] or "").strip())
        if trigger_options.get("comment_ai_remove_key"):
            self.store.save_ai_api_key("")
        elif trigger_options.get("comment_ai_api_key"):
            # Em branco mantém; valor novo substitui sem voltar
            # para tela/log.
            self.store.save_ai_api_key(
                trigger_options["comment_ai_api_key"])
        if comment_period is not None:
            self.store.set_state(
                "comment_auto_period_days", str(comment_period))
        self.store.set_state("auto_trigger_type", trigger_type)
        self.store.set_state(
            "auto_trigger_keywords", "\n".join(trigger_keywords))
        self.store.set_state("auto_trigger_regex", trigger_regex)
        self.store.set_state("comment_trigger_type", comment_trigger_type)
        self.store.set_state(
            "comment_trigger_regex", comment_trigger_regex)
        self.store.set_state("auto_expire_minutes", str(expire))
        self.store.set_state("auto_debounce_seconds", str(debounce))
        self.store.set_state("auto_typing_delay_ms", str(typing_ms))
        self.store.set_state(
            "auto_unknown_text", "\n".join(unknown_texts))
        self.store.set_state(
            "auto_finish_keywords", "\n".join(finish_keywords))
        for name, value in flags.items():
            self.store.set_state(name, "1" if value else "0")
        self.store.set_state("auto_ignore_list", "\n".join(ignore_list))
        # Marcadores dos exemplos: campo enviado pela tela (mesmo
        # apagado) não volta a mostrar exemplo; campo ausente mantém.
        self.store.set_state("auto_example_dm_saved", "1")
        if comment_auto_keywords is not None:
            self.store.set_state(
                "auto_example_comment_keywords_saved", "1")
        if comment_auto_text is not None:
            self.store.set_state("auto_example_comment_saved", "1")
        if trigger_options.get("comment_dm_text") is not None:
            self.store.set_state("auto_example_comment_dm_saved", "1")
        if trigger_options.get("comment_dm_notice_text") is not None:
            self.store.set_state(
                "auto_example_comment_dm_notice_saved", "1")
        if trigger_options.get("auto_unknown_text") is not None:
            self.store.set_state("auto_example_unknown_saved", "1")
        # Ligou/desligou comentários no painel: acorda a varredura já.
        self._comment_wake.set()
        # Idem solicitações: ligou, aceita as paradas sem esperar.
        self._requests_wake.set()
        if not auto_enabled:
            self._cancel_all_auto_messages()
        else:
            threading.Thread(
                target=lambda: self.scan_auto_message_backlog(force=True),
                daemon=True).start()
        self.note(
            "Configurações da Caixinha salvas "
            f"(enter={'sim' if enter_to_send else 'não'}, "
            f"automática={'ligada' if auto_enabled else 'desligada'}, "
            f"espera={delay:g} min, versões={len(texts)}, modo={mode}, "
            f"comentários-chave={'ligada' if comment_enabled else 'desligada'}, "
            f"comentários no ATTO={comment_atto_filter or 'ainda não escolhido'})"
        )
        if comment_atto_filter not in (None, "nao_enviar"):
            self._deliver_existing_comments_to_atto(limit=20)
        return self.caixinha_settings()

    def caixinha_publish(self, chat, message):
        if not isinstance(message, dict) or message.get("from_me"):
            return
        msg_id = str(message.get("id") or message.get("server_id") or "")
        chat_id = str((chat or {}).get("id") or message.get("chat_id") or "")
        if not msg_id or not chat_id:
            return
        kind = message.get("kind") or "text"
        text = message.get("text") or ""
        if not text:
            text = "[imagem]" if kind == "image" else f"[{kind}]"
        with self._caixinha_lock:
            if msg_id in self._caixinha_seen:
                return
            self._caixinha_seen.add(msg_id)
            if len(self._caixinha_seen) > 500:
                self._caixinha_seen = set(list(self._caixinha_seen)[-300:])
            self._caixinha_seq += 1
            self._caixinha_items.append({
                "seq": self._caixinha_seq,
                "id": msg_id,
                "chat_id": chat_id,
                "chat_name": (chat or {}).get("name") or chat_id,
                "text": text,
            })
            self._caixinha_items = self._caixinha_items[-100:]

    def caixinha_events(self, since):
        with self._caixinha_lock:
            if since is None:
                return self._caixinha_seq, []
            return self._caixinha_seq, [
                item for item in self._caixinha_items if item["seq"] > since
            ]

    def record_message(self,direction,chat_id,text,name=""):
        with self._ledger_lock:
            self._ledger_seq+=1
            self._message_ledger.append({"seq":self._ledger_seq,"direction":direction,"chat_id":str(chat_id or ""),"name":str(name or ""),"text":str(text or ""),"at":self._now()})
            self._message_ledger=self._message_ledger[-500:]
    def message_list(self,direction="recebidas",filtro="todas"):
        with self._ledger_lock: items=[dict(x) for x in self._message_ledger]
        sent_seq={}
        for x in items:
            if x["direction"]=="enviada": sent_seq[x["chat_id"]]=max(sent_seq.get(x["chat_id"],0),x["seq"])
        out=[]
        want="recebida" if direction=="recebidas" else "enviada"
        for x in reversed(items):
            if x["direction"]!=want: continue
            x["respondida"]=sent_seq.get(x["chat_id"],0)>x["seq"] if want=="recebida" else True
            if filtro=="respondidas" and not x["respondida"]: continue
            if filtro=="nao_respondidas" and x["respondida"]: continue
            out.append(x)
        return out

    def send_dm_from_caixinha(self, chat_id, text, client_id, _auto=False):
        """Envio do painel pela MESMA fila/trava do Chatwoot.

        Um robô só, sem duplicar: client_id repetido não reenvia;
        falha volta visível para a tela, nunca sucesso falso.
        """
        chat_id = str(chat_id or "").strip()
        text = str(text or "").strip()
        client_id = str(client_id or "").strip() or f"caixinha-{uuid.uuid4().hex[:16]}"
        if not chat_id:
            return {"ok": False, "erro": "faltou a conversa (sem identificador, não envio no escuro)"}
        if not text:
            return {"ok": False, "erro": "escreva o texto antes de enviar"}
        if not self.robot_enabled():
            return {"ok": False, "erro": "o robô está desligado no painel; toque em Ligar robô para enviar (a sessão continua guardada)"}
        if not self.guard.allow_query():
            return {"ok": False, "erro": "o robô está desconectado (sessão caiu); retome na página de status"}
        if not _auto:
            # Resposta humana pelo painel: para o robô neste episódio
            # (se a opção estiver ligada; padrão ligado, como antes).
            self._human_replied(chat_id, text)
        with self._caixinha_lock:
            if client_id in self._caixinha_send_seen:
                return {"ok": True, "duplicado_ignorado": True}
            self._caixinha_send_seen.add(client_id)
            if len(self._caixinha_send_seen) > 500:
                self._caixinha_send_seen = set(list(self._caixinha_send_seen)[-300:])
        self._send_begin()
        try:
            ok, erro = self._send_dm_attempts(
                None, chat_id, text, f"caixinha:{client_id}", client_id,
                notify=False,
            )
        finally:
            self._send_end()
        if ok:
            return {"ok": True}
        # Falha explícita pode ser tentada de novo pela pessoa com um
        # clique novo; o mesmo client_id só protege clique duplo.
        with self._caixinha_lock:
            self._caixinha_send_seen.discard(client_id)
        return {"ok": False, "erro": erro or "falhou ao enviar"}

    # -- sessão do robô por conversa (expira/pausa/encerra) -----------

    def _auto_session_touch(self, chat_id, settings, now=None):
        """Registra atividade; sessão expirada recomeça do zero.

        Expirar (minutos sem atividade, 0 = nunca): limpa pausa de
        palavra de saída/encerramento e a marca de primeira mensagem,
        para o fluxo começar de novo como sessão nova.
        """
        now = time.time() if now is None else now
        expire = float(settings.get("auto_expire_minutes") or 0) * 60
        last = self.store.get_state(f"auto_session_activity:{chat_id}")
        try:
            last = float(last) if last else None
        except (TypeError, ValueError):
            last = None
        if expire > 0 and last is not None and now - last > expire:
            self.store.set_state(f"auto_session_paused:{chat_id}", "")
            self.store.set_state(
                f"auto_message_first_seen:{chat_id}", "")
            self._cancel_auto_message(chat_id)
        self.store.set_state(f"auto_session_activity:{chat_id}", str(now))

    def _auto_session_paused(self, chat_id, settings, now=None):
        paused = self.store.get_state(f"auto_session_paused:{chat_id}")
        if not paused:
            return False
        expire = float(settings.get("auto_expire_minutes") or 0) * 60
        if expire <= 0:
            return True
        now = time.time() if now is None else now
        try:
            return now - float(paused) <= expire
        except (TypeError, ValueError):
            return True

    def _pause_auto_session(self, chat_id, reason):
        self._cancel_auto_message(chat_id)
        self.store.set_state(
            f"auto_session_paused:{chat_id}", str(time.time()))
        self.note(
            f"Robô pausado nesta conversa ({reason}, "
            f"chat ...{str(chat_id)[-4:]})")

    def _human_replied(self, chat_id, text=None):
        """Humano respondeu (painel/ATTO/celular).

        Parar o robô ao responder (padrão): cancela a automática
        pendente deste episódio. Escutar minhas mensagens: palavra de
        saída minha pausa a sessão e gatilho meu também agenda.
        """
        settings = self.caixinha_settings()
        self._auto_session_touch(chat_id, settings)
        if settings.get("auto_listening_from_me") and text:
            if self._auto_finish_match(text, settings):
                self._pause_auto_session(chat_id, "palavra de saída minha")
                return
            if not settings.get("auto_stop_bot_from_me", True):
                self._schedule_auto_message(
                    chat_id, text=text,
                    episode=f"from-me-{hashlib.sha256(str(text).encode()).hexdigest()[:12]}")
                return
        if settings.get("auto_stop_bot_from_me", True):
            self._cancel_auto_message(chat_id)

    def _auto_finish_match(self, text, settings):
        from .triggers import match_trigger
        return match_trigger(
            text, "contem", settings.get("auto_finish_keywords") or ())

    def _auto_delay_seconds(self, settings):
        override = float(getattr(self.config, "auto_message_delay_seconds", 0) or 0)
        return override if override > 0 else float(settings["auto_message_delay_minutes"]) * 60

    def _persist_auto_timers(self):
        # Chamado com _auto_lock. Guarda vencimento (epoch) para retomar
        # após reinício sem disparar rajada nem mandar para quem já foi
        # respondido enquanto a ponte estava fora (vencido é descartado
        # e redescoberto na varredura de aguardando).
        data = {
            chat: {"due": item[2], "episode": item[3],
                   "kind": item[4] if len(item) > 4 else "automatica"}
            for chat, item in self._auto_timers.items()}
        try:
            self.store.set_state("auto_message_pending", json.dumps(data))
        except Exception:  # noqa: BLE001
            pass

    def _restore_auto_timers(self):
        try:
            raw = self.store.get_state("auto_message_pending")
            data = json.loads(raw) if raw else {}
        except Exception:  # noqa: BLE001
            data = {}
        now = time.time()
        for chat_id, item in (data or {}).items():
            # Formato antigo: só o vencimento. Novo: {due, episode}.
            due = item.get("due") if isinstance(item, dict) else item
            episode = item.get("episode", "") if isinstance(item, dict) else ""
            kind = item.get("kind", "automatica") if isinstance(item, dict) else "automatica"
            try:
                remaining = float(due) - now
            except (TypeError, ValueError):
                continue
            if remaining > 0:
                self._schedule_auto_message(
                    str(chat_id), delay=remaining, restore=True,
                    episode=str(episode or ""), kind=str(kind or "automatica"))

    def _schedule_auto_message(self, chat_id, delay=None, restore=False,
                               episode="", is_first=None, text=None,
                               identifiers=(), kind=None):
        """Agenda (sem resetar quem já aguarda) respeitando espera,
        cooldown por conversa e ritmo global anti-rajada.

        Modos (escolha dela na tela):
        - primeira: só a primeira mensagem da conversa agenda; depois
          nunca mais nessa conversa (registro permanente no banquinho),
          mesmo se a resposta humana cancelar o envio antes do prazo.
        - cada_mensagem: cada novo episódio sem resposta agenda de
          novo, respeitando espera (5 min padrão), cooldown e rajada;
          várias mensagens seguidas viram uma automática só.
        is_first=False vem da varredura quando o histórico prova que
        não é a primeira (conversa antiga não dispara no modo primeira).
        """
        chat_id = str(chat_id or "")
        if not chat_id:
            return False
        settings = self.caixinha_settings()
        kind = kind or "automatica"
        if not restore:
            from .triggers import is_ignored, match_trigger
            if is_ignored(
                    (chat_id,) + tuple(identifiers or ()),
                    settings.get("auto_ignore_list")):
                return False
            self._auto_session_touch(chat_id, settings)
            if text is not None and self._auto_finish_match(text, settings):
                self._pause_auto_session(chat_id, "palavra de saída")
                return False
            if self._auto_session_paused(chat_id, settings):
                return False
            if text is not None and kind == "automatica":
                matched = match_trigger(
                    text, settings.get("auto_trigger_type"),
                    settings.get("auto_trigger_keywords"),
                    settings.get("auto_trigger_regex"))
                if not matched:
                    # Gatilho não casou: resposta de "não entendi" se
                    # houver texto configurado; senão, nada (como hoje).
                    if not settings.get("auto_unknown_texts"):
                        return False
                    kind = "desconhecida"
        first_key = f"auto_message_first_seen:{chat_id}"
        if not restore:
            already_seen = bool(self.store.get_state(first_key))
            if settings["auto_message_mode"] == "primeira" and (
                    already_seen or is_first is False):
                if not already_seen:
                    self.store.set_state(first_key, str(time.time()))
                return False
            if not already_seen:
                # Marca a conversa como já vista nos dois modos: trocar
                # para "primeira" depois não faz conversa antiga virar
                # primeira de novo.
                self.store.set_state(first_key, str(time.time()))
        texts_available = (
            settings.get("auto_unknown_texts")
            if kind == "desconhecida" else settings["auto_message_texts"])
        if not settings["auto_message_enabled"] or not texts_available:
            return False
        episode = str(episode or "")
        if episode and self.store.get_state(
                f"auto_message_last_episode:{chat_id}") == episode:
            # Mesma última mensagem já recebeu automática: replay/
            # rescan não dispara de novo, mesmo com cooldown zerado.
            return False
        now_mono = time.monotonic()
        wait = self._auto_delay_seconds(settings) if delay is None else float(delay)
        if not restore:
            last = self.store.get_state(f"auto_message_last_at:{chat_id}")
            try:
                elapsed = time.time() - float(last) if last else None
            except (TypeError, ValueError):
                elapsed = None
            cooldown = float(settings["auto_message_cooldown_minutes"]) * 60
            if elapsed is not None and elapsed < cooldown:
                wait = max(wait, cooldown - elapsed)
        if not restore:
            # Debounce: junta mensagens curtas seguidas numa só — o
            # disparo espera esse tempo após a ÚLTIMA mensagem (sem
            # encurtar a espera principal de ninguém responder).
            self._auto_last_message_at[chat_id] = time.monotonic()
            wait = max(wait, float(
                settings.get("auto_debounce_seconds") or 0))
        interval = float(getattr(self.config, "auto_message_min_interval_seconds", 20) or 0)
        with self._auto_lock:
            if chat_id in self._auto_timers:
                # Já aguardando: episódio novo atualiza o alvo (a
                # última mensagem é a que vale) sem resetar o prazo
                # principal; o debounce adia no disparo se precisar.
                item = self._auto_timers[chat_id]
                if episode and not restore:
                    self._auto_timers[chat_id] = (
                        item[0], item[1], item[2], episode,
                        kind if len(item) > 4 else "automatica")
                    self._persist_auto_timers()
                return False
            due_mono = max(now_mono + wait, self._auto_next_slot)
            self._auto_next_slot = due_mono + interval
            generation = self._auto_generation.get(chat_id, 0) + 1
            self._auto_generation[chat_id] = generation
            timer = threading.Timer(
                max(0.0, due_mono - now_mono),
                self._fire_auto_message, args=(chat_id, generation))
            timer.daemon = True
            self._auto_timers[chat_id] = (
                timer, generation,
                time.time() + max(0.0, due_mono - now_mono), episode, kind)
            self._persist_auto_timers()
        timer.start()
        return True

    def _cancel_auto_message(self, chat_id):
        chat_id = str(chat_id or "")
        with self._auto_lock:
            item = self._auto_timers.pop(chat_id, None)
            self._auto_generation[chat_id] = self._auto_generation.get(chat_id, 0) + 1
            if item:
                item[0].cancel()
                self._persist_auto_timers()
        return bool(item)

    def _cancel_all_auto_messages(self):
        with self._auto_lock:
            items = list(self._auto_timers.values())
            self._auto_timers.clear()
            for chat_id in list(self._auto_generation):
                self._auto_generation[chat_id] += 1
            self._persist_auto_timers()
        for timer, *_rest in items:
            timer.cancel()

    def _fire_auto_message(self, chat_id, generation):
        with self._auto_lock:
            item = self._auto_timers.get(chat_id)
            if not item or item[1] != generation:
                return
            episode = item[3] if len(item) > 3 else ""
            kind = item[4] if len(item) > 4 else "automatica"
            self._auto_timers.pop(chat_id, None)
            self._persist_auto_timers()
        if not self.robot_enabled():
            return
        settings = self.caixinha_settings()
        texts = (settings.get("auto_unknown_texts")
                 if kind == "desconhecida"
                 else settings["auto_message_texts"])
        if not settings["auto_message_enabled"] or not texts:
            return
        if self._auto_session_paused(chat_id, settings):
            return
        debounce = float(settings.get("auto_debounce_seconds") or 0)
        last_message = self._auto_last_message_at.get(chat_id)
        if debounce > 0 and last_message is not None:
            remaining = debounce - (time.monotonic() - last_message)
            if remaining > 0:
                # Chegou mensagem curta nova: junta tudo e espera o
                # debounce a partir dela, sem duplicar automática.
                self._schedule_auto_message(
                    chat_id, delay=remaining, restore=True,
                    episode=episode, kind=kind)
                return
        if not self.guard.allow_query():
            # Adiada de verdade: antes o temporizador era descartado e
            # a automática sumia sem ninguém saber (parecia quebrada).
            self.note(f"Mensagem automática adiada: robô desconectado (chat ...{str(chat_id)[-4:]}); tento de novo em 60s")
            self._schedule_auto_message(
                chat_id, delay=60, restore=True, episode=episode, kind=kind)
            return
        typing_ms = float(settings.get("auto_typing_delay_ms") or 0)
        if typing_ms > 0:
            time.sleep(min(typing_ms, 10000) / 1000.0)
        choices = [t for t in texts if t != self._auto_last_text.get(chat_id)] or texts
        text = random.choice(choices)
        self._auto_last_text[chat_id] = text
        # Marca a tentativa antes: incerto/falha não vira rajada; novo
        # episódio só após cooldown e nova mensagem da pessoa.
        self.store.set_state(f"auto_message_last_at:{chat_id}", str(time.time()))
        if episode:
            self.store.set_state(
                f"auto_message_last_episode:{chat_id}", episode)
        # client_id determinístico por episódio: disparo repetido do
        # mesmo episódio é deduplicado pelo TikSocket, não duplica.
        client_id = (
            f"auto-{hashlib.sha256((chat_id + chr(31) + episode).encode()).hexdigest()[:16]}"
            if episode else f"auto-{uuid.uuid4().hex[:16]}")
        result = self.send_dm_from_caixinha(
            chat_id, text, client_id, _auto=True)
        if result.get("ok"):
            self._auto_session_touch(chat_id, settings)
            if not settings.get("auto_keep_open", True):
                # Não manter aberta: encerra a sessão do robô nesta
                # conversa (volta só quando a sessão expirar).
                self.store.set_state(
                    f"auto_session_paused:{chat_id}", str(time.time()))
            self.note(f"Mensagem automática de espera enviada (chat ...{str(chat_id)[-4:]})")
        else:
            self.note("Mensagem automática NÃO enviada "
                      f"(chat ...{str(chat_id)[-4:]}): {result.get('erro')}")

    def _maybe_auto_message(self, chat_id):
        """Compat: DM nova ao vivo agenda; não envia na hora."""
        return self._schedule_auto_message(chat_id)

    def scan_auto_message_backlog(self, chats=None, force=False, throttle=False):
        """Inclui todo mundo aguardando: última mensagem da conversa é
        da pessoa (sem resposta nossa depois). Respeita a espera de
        5 min a partir da descoberta e o ritmo anti-rajada; quem já
        está agendado não tem o prazo resetado."""
        if not self.robot_enabled():
            return 0
        settings = self.caixinha_settings()
        if not settings["auto_message_enabled"] or not self.guard.allow_query():
            return 0
        now = time.monotonic()
        if throttle and not force and now - self._last_backlog_scan_at < 120:
            # Resync repetido não relê todas as conversas: era leitura
            # longa segurando a página e estourando a fila do envio.
            return 0
        self._last_backlog_scan_at = now
        if chats is None:
            try:
                chats = self.tiktok.chats()
            except Exception as exc:  # noqa: BLE001
                self._guard_logged_out(exc, "ponte-auto-backlog", suspect=True)
                self.note(f"Não consegui varrer aguardando resposta: {exc}")
                return 0
        scheduled = 0
        for chat in (chats or [])[:50]:
            if self._sends_active > 0:
                # Envio começou: varredura para na hora, não disputa.
                break
            if not isinstance(chat, dict) or not chat.get("id"):
                continue
            chat_id = str(chat["id"])
            try:
                messages = self.tiktok.messages(chat_id)
            except Exception as exc:  # noqa: BLE001
                if self._guard_logged_out(exc, "ponte-auto-backlog", suspect=True):
                    break
                continue
            messages = self._sort_dm_messages(messages)
            self._seen_carona(chat_id, messages)
            if not messages:
                continue
            last = messages[-1]
            if not last.get("from_me") and (
                    not self._dm_stamp(last) or self._is_old_dm(last)):
                # Antiga ou sem horário confiável só aparecendo na
                # varredura não é mensagem nova: automática não dispara.
                continue
            if last.get("from_me"):
                self._human_replied(chat_id, last.get("text"))
                # Conversa com resposta nossa não é primeira: registra
                # para o modo "primeira" nunca disparar nela depois.
                self.store.set_state(
                    f"auto_message_first_seen:{chat_id}", str(time.time()))
            elif self._schedule_auto_message(
                    chat_id, episode=self._dm_episode(chat_id, last),
                    is_first=(len(messages) == 1),
                    text=last.get("text") or "",
                    identifiers=(chat.get("name"),)):
                scheduled += 1
        if scheduled:
            self.note(f"Automática de espera: {scheduled} conversa(s) aguardando incluída(s)")
        return scheduled

    # -- utilidades -----------------------------------------------------

    def note(self, message):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
        self.recent_lines.append(line)
        self.log.info(message)

    def stop(self):
        self._stop.set()
        self._cancel_all_auto_messages()

    @staticmethod
    def _now():
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _friendly_error(self, exc):
        code = str(getattr(exc, "code", "") or "")
        if code in _FRIENDLY_ERRORS:
            return _FRIENDLY_ERRORS[code]
        text = str(exc)
        lowered = text.lower()
        if isinstance(exc, TimeoutError) or "timed out" in lowered \
                or "timeout" in lowered:
            return _FRIENDLY_ERRORS["timeout"]
        if any(marker in lowered for marker in (
                "connection refused", "errno 111", "urlopen error",
                "connection reset", "errno 104", "network is unreachable",
                "name or service not known", "temporary failure in name")):
            return ("o robô parece desligado ou ainda ligando; "
                    "confira se o Docker está ligado e tente de novo")
        if any(marker in lowered for marker in (
                "urlopen", "errno", "traceback")):
            return "não consegui falar com o robô agora; tente de novo"
        return text[:200] or "erro desconhecido"

    # -- trava de status real -------------------------------------------

    @staticmethod
    def _is_logged_out(exc):
        code = str(getattr(exc, "code", "") or "").lower()
        text = str(exc or "").lower()
        return code == "logged_out" or any(
            marker in text
            for marker in ("logged_out", "login expired", "session ended",
                           "no session is running", "no session running",
                           "sem sessão no robô", "relttk não conectado")
        )

    def _confirm_logged_out(self, process):
        """Confirma queda com leitura autenticada de verdade.

        Sinal espurio do listener/poll nao derruba sessao boa: se me()
        responde, ignora e registra. So falha logged_out na prova
        para tudo. Erro de ritmo/rede nao confirma nem conecta.
        """
        if self._confirming_logged_out:
            return False
        self._confirming_logged_out = True
        try:
            self.tiktok.me()
        except Exception as exc:  # noqa: BLE001
            if self._is_logged_out(exc):
                self.connection = "fechado"
                self.guard.on_logged_out(process=process)
                self.guard.log_outbound(
                    "logged_out_confirmado", process=process,
                    motivo="leitura_autenticada_falhou")
                return True
            self.guard.log_outbound(
                "logged_out_nao_confirmado", process=process,
                motivo=str(getattr(exc, "code", "") or "erro_leitura")[:40])
            return False
        finally:
            self._confirming_logged_out = False
        if not self.guard.mark_authenticated_read(process="ponte-confirmacao"):
            # Trava ja parada por logged_out: leitura nao religa sozinha
            # nem pode registrar "sessao viva" falsa.
            self.connection = "fechado"
            return False
        self.connection = "aberto"
        self.guard.log_outbound(
            "logged_out_suspeito_ignorado", process=process,
            motivo="leitura_autenticada_ok")
        self.note("Sinal de queda ignorado: leitura autenticada confirmou sessao viva")
        return False

    def _guard_logged_out(self, exc, process, suspect=False):
        if not self._is_logged_out(exc):
            return False
        if suspect:
            return self._confirm_logged_out(process)
        # Falha logged_out numa leitura central (chats/envio/reload)
        # ja e a confirmacao: para tudo sem consultar de novo.
        self.connection = "fechado"
        self.guard.on_logged_out(process=process)
        return True

    def _pause_scans_after_login(self):
        self._scan_pause_until = time.monotonic() + POST_LOGIN_SCAN_PAUSE_SECONDS
        self._scan_pause_logged = False
        self.guard.log_outbound(
            "varredura_pausada_pos_login",
            pausa_s=POST_LOGIN_SCAN_PAUSE_SECONDS)

    def status_text(self):
        return self.guard.status_text()

    def reload_session(self, manual=False):
        """Recarrega a sessao salva e prova com leitura autenticada.

        Respeita a trava: parado por logged_out, so entra como retomada
        manual explicita (manual=True, acao autenticada da dona); sem
        isso falha visivel sem consultar. Recarregar NAO marca
        conectado: so a leitura autenticada (chats) marca.
        """
        if not self.guard.allow_query():
            if not manual:
                return {"reloaded": False, "probe_ok": False,
                        "error": "parado por logged_out: recarga so como retomada manual"}
            self.guard.manual_resume()
        try:
            result = self.tiktok.reload_session()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-reload")
            return {"reloaded": False, "probe_ok": False, "error": str(exc)[:200]}
        try:
            self.tiktok.chats()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-reload-prova")
            return {"reloaded": True, "probe_ok": False, "error": str(exc)[:200],
                    "result": result}
        self.guard.mark_authenticated_read(process="ponte-reload")
        self.connection = "aberto"
        self.last_error = ""
        return {"reloaded": True, "probe_ok": True, "result": result}

    # -- recuperação offline (PC desligado à noite) ----------------------

    def _touch_online(self, force=False):
        """Sinal de vida no banquinho, no máximo 1x/min."""
        now = time.time()
        if not force and now - self._last_online_touch_at < 60:
            return
        self._last_online_touch_at = now
        try:
            self.store.set_state("last_online_at", str(now))
        except Exception:  # noqa: BLE001 - sinal nunca derruba a ponte
            pass

    def _last_online_at(self):
        try:
            return float(self.store.get_state("last_online_at") or 0)
        except (TypeError, ValueError):
            return 0.0

    def _dm_hold_cutoff(self, now=None):
        """Instante mais antigo que ainda entra como mensagem nova.

        Normal: 24 h atrás. Na subida depois de ficar fora: o último
        sinal de vida menos a margem, sem passar do teto de 7 dias.
        """
        now = time.time() if now is None else float(now)
        normal = now - self.OLD_DM_HOLD_SECONDS
        if self._catchup_pending and self._offline_cutoff is not None:
            return min(normal, max(
                self._offline_cutoff, now - self.CATCHUP_MAX_SECONDS))
        return normal

    @staticmethod
    def _chat_signature(chat):
        """Assinatura da prévia da conversa (nome/prévia/data).

        unread do TikSocket é só sim/não e some se ela leu no
        celular; prévia/data mudada denuncia mensagem nova mesmo
        com a conversa já lida.
        """
        raw = chr(31).join(str((chat or {}).get(key) or "") for key in (
            "name", "preview", "date", "last_message", "last_text"))
        if not raw.strip(chr(31)):
            return ""
        return hashlib.sha256(raw.encode()).hexdigest()

    def _chat_has_news(self, chat):
        """True se unread ou se a prévia mudou desde a última leitura."""
        if not isinstance(chat, dict) or not chat.get("id"):
            return False
        if chat.get("unread"):
            return True
        sig = self._chat_signature(chat)
        if not sig:
            return False
        stored = self.store.get_state(f"chat_sig:{chat['id']}")
        return bool(stored and stored != sig)

    def _remember_chat_signature(self, chat):
        sig = self._chat_signature(chat)
        if sig and isinstance(chat, dict) and chat.get("id"):
            self.store.set_state(f"chat_sig:{chat['id']}", sig)

    # -- escuta de DMs (SSE) --------------------------------------------

    def sse_loop(self):
        backoff = 15
        while not self._stop.is_set():
            if not self.robot_enabled() or not self.guard.allow_query():
                # Desligado no painel ou parado por logged_out: zero
                # reconexão/consulta até ligar/retomar manualmente.
                # A sessão guardada não é tocada.
                self._stop.wait(30)
                continue
            try:
                self.note("Conectando ao TikSocket (eventos)...")
                for event, payload in self.tiktok.events():
                    if self._stop.is_set():
                        return
                    backoff = 15
                    self.handle_event(event, payload)
                # O stream fechou sem erro: espera antes de reconectar.
                self.note(f"Stream de eventos fechou; reconectando em {backoff}s")
            except Exception as exc:  # noqa: BLE001 - reconectar sempre
                self.last_error = f"eventos: {exc}"
                if self._guard_logged_out(exc, "ponte-sse"):
                    self.note("Sessão caiu (logged_out): consultas paradas até retomada manual")
                    continue
                self.note(f"Eventos do TikTok caíram ({exc}); tentando de novo em {backoff}s")
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 300)

    def watchdog_loop(self, interval_seconds=300):
        """Mantém a escuta viva sem depender de aba/painel aberto.

        A página aberta recarregava e chamava chats()/login_state(),
        acordando o listener do TikSocket; sem aba, nada chamava e as
        DMs paravam até reabrir. Esta vigia de fundo faz o mesmo resync
        coalescido a cada 5 minutos no modo leve (o aviso instantâneo
        SSE continua na hora), respeitando logged_out e envio ativo.
        """
        while not self._stop.wait(interval_seconds):
            if (self.robot_enabled() and self.guard.allow_query()
                    and self._sends_active == 0):
                self._touch_online()
                try:
                    self.process_send_retries_once()
                except Exception as exc:  # noqa: BLE001
                    self.note(f"Falha na fila de reenvio: {exc}")
                self.resync()
                # Visto silencioso: rodada leve a cada poucos minutos,
                # só conversa aguardando visto e sem não-lida nossa.
                now = time.monotonic()
                if now - self._seen_watch_last_at >= \
                        self._seen_watch_interval:
                    self._seen_watch_last_at = now
                    try:
                        self.check_seen_once()
                    except Exception as exc:  # noqa: BLE001
                        self.note(f"Falha na vigia do visto: {exc}")

    # -- solicitações de mensagem (aceitar todas) -----------------------
    # Pedido dela (2026-12-28): "você tem uma solicitação de mensagem"
    # e a DM não aparece enquanto não aceita — havia 115 paradas.
    # Caminho real do TikSocket fixado: GET /requests lista e
    # POST /requests/{chat} aceita (patch 0008 traduz os rótulos
    # pt-BR "Solicitações de mensagem"/"Aceitar"). Só solicitação de
    # mensagem, nunca login/segurança.

    def accept_requests_enabled(self):
        stored = self.store.get_state("accept_message_requests")
        if stored is not None:
            return stored == "1"
        return bool(getattr(self.config, "accept_message_requests", True))

    def requests_loop(self, interval_seconds=1800):
        """Vigia leve: aceita as paradas e as novas, em rodadas.

        Rodada cheia (bateu o limite) volta logo para continuar a
        fila das antigas; rodada vazia espera o intervalo normal.
        """
        while not self._stop.is_set():
            accepted = 0
            try:
                accepted = self.accept_message_requests_once()
            except Exception as exc:  # noqa: BLE001 - vigia não morre
                self.note(f"Falha na vigia de solicitações: {exc}")
            wait = 300 if accepted >= self._requests_limit_per_round \
                else interval_seconds
            self._requests_wake.wait(wait)
            self._requests_wake.clear()

    def accept_message_requests_once(self, limit=None):
        if not _HEAVY_SCAN_LOCK.acquire(blocking=False):
            return 0
        try:
            return self._accept_message_requests_once(limit=limit)
        finally:
            _HEAVY_SCAN_LOCK.release()

    def _accept_message_requests_once(self, limit=None):
        """Uma rodada: lista, aceita até o limite, resync no fim.

        Devolve quantas aceitou. Respeita robô desligado, logged_out
        e envio ativo; falha fica visível nos eventos (sem virar
        conversa) e a conversa que falhou descansa 30 min para não
        martelar a mesma solicitação.
        """
        if (not self.robot_enabled() or not self.heavy_reads_enabled()
                or not self.accept_requests_enabled()):
            return 0
        if not self.guard.allow_query() or self._sends_active > 0:
            return 0
        if time.monotonic() < self._requests_unavailable_until:
            return 0
        limit = max(1, min(int(
            self._requests_limit_per_round if limit is None else limit), 3))
        now_mono = time.monotonic()
        self._requests_failed_until = {
            k: v for k, v in self._requests_failed_until.items()
            if v > now_mono}
        try:
            requests = self.tiktok.message_requests()
        except Exception as exc:  # noqa: BLE001
            if self._guard_logged_out(exc, "ponte-solicitacoes"):
                self.note(
                    "Sessão caiu (logged_out): solicitações paradas")
                return 0
            message = str(exc)
            if getattr(exc, "status", None) == 501 or str(
                    getattr(exc, "code", "") or "") == "not_supported":
                # Endpoint existe no código fixado, mas o TikTok web
                # desta conta não mostra a entrada de solicitações
                # (NotSupported/501). Avisa na tela/evento uma vez e
                # descansa 1 h em vez de martelar e fingir aceito.
                aviso = (
                    "aceitar solicitação de mensagem não está "
                    "disponível nesta versão/conta do TikTok web "
                    "(o robô não achou a entrada de solicitações); "
                    "aceite na mão no TikTok por enquanto")
                if self.store.get_state("requests_unavailable") != aviso:
                    self.store.set_state("requests_unavailable", aviso)
                    self.guard.log_outbound(
                        "solicitacoes_indisponivel", status=501)
                    self.note(f"Solicitações: {aviso}")
                self._requests_unavailable_until = (
                    time.monotonic() + 3600)
                return 0
            if "no message requests" in message.lower():
                # Sem entrada de solicitações na tela = nenhuma
                # parada; não é erro para repetir nos eventos.
                return 0
            if message != self._requests_last_error:
                self._requests_last_error = message
                self.note(
                    f"Não consegui listar as solicitações de mensagem: {exc}")
            return 0
        self._requests_last_error = ""
        if self.store.get_state("requests_unavailable"):
            self.store.set_state("requests_unavailable", "")
        if not isinstance(requests, list) or not requests:
            return 0
        now = time.monotonic()
        accepted = []
        for chat in requests:
            if len(accepted) >= limit:
                break
            if self._sends_active > 0 or not self.robot_enabled():
                break
            if not isinstance(chat, dict):
                continue
            chat_id = str(chat.get("id") or "")
            if not chat_id:
                continue
            if self._requests_failed_until.get(chat_id, 0) > now:
                continue
            try:
                self.tiktok.accept_request(chat_id)
            except Exception as exc:  # noqa: BLE001 - visível, sem travar
                if self._guard_logged_out(exc, "ponte-solicitacoes"):
                    self.note(
                        "Sessão caiu (logged_out) aceitando solicitação")
                    break
                if getattr(exc, "status", None) == 501:
                    aviso = (
                        "aceitar solicitação de mensagem não está "
                        "disponível nesta versão/conta do TikTok web; "
                        "aceite na mão no TikTok por enquanto")
                    self.store.set_state("requests_unavailable", aviso)
                    self._requests_unavailable_until = (
                        time.monotonic() + 3600)
                    self.note(f"Solicitações: {aviso}")
                    break
                self._requests_failed_until[chat_id] = now + 1800
                self.guard.log_outbound(
                    "solicitacao_aceite_falhou", chat_tail=chat_id[-4:])
                self.note(
                    "Não consegui aceitar a solicitação de "
                    f"{chat.get('name') or chat_id}: {exc}")
                continue
            accepted.append(chat)
            self.guard.log_outbound(
                "solicitacao_aceita", chat_tail=chat_id[-4:])
            if self._requests_pause_seconds > 0:
                self._stop.wait(self._requests_pause_seconds)
        if accepted:
            names = ", ".join(
                str(c.get("name") or c.get("id")) for c in accepted[:5])
            self.note(
                f"Solicitações de mensagem aceitas: {len(accepted)} "
                f"({names}{'...' if len(accepted) > 5 else ''}); "
                "sincronizando para cair no ATTO")
            # Resync entrega as não lidas sem duplicar (IDs no
            # banquinho barram as já entregues).
            self.resync(force=True)
            for chat in accepted:
                chat_id = str(chat.get("id") or "")
                if chat_id and not self.store.get_conversation(chat_id):
                    # Já estava lida no TikTok (resync só pega não
                    # lidas) ou conversa nova: entrega a cauda direto.
                    self._deliver_accepted_request(chat)
        return len(accepted)

    def _deliver_accepted_request(self, chat):
        chat_id = str(chat.get("id") or "")
        if not chat_id:
            return
        try:
            messages = self.tiktok.messages(chat_id)
        except Exception as exc:  # noqa: BLE001
            self.note(
                "Aceitei a solicitação, mas não consegui ler a conversa "
                f"de {chat.get('name') or chat_id}: {exc}")
            return
        messages = self._sort_dm_messages(messages)
        self._seen_carona(chat_id, messages)
        candidates, allow_fps = self._resync_candidates(chat, messages)
        incoming = [i for i, m in enumerate(messages)
                    if not m.get("from_me") and self._dm_ids(m)]
        # Sem âncora conhecida, só a cauda (últimas 5 recebidas):
        # a solicitação aparece no ATTO sem inundar com histórico
        # inteiro de conversa antiga.
        if len(candidates) > 5 and len(candidates) == len(incoming):
            candidates = set(incoming[-5:])
        stamps = self._dm_effective_stamps(messages)
        for index, message in enumerate(messages):
            if message.get("from_me"):
                self._confirm_echo(chat, message)
                continue
            if index not in candidates:
                # Sem horário não registra como histórico definitivo:
                # leitura futura com horário ainda pode entregar.
                if stamps[index] is not None:
                    self._baseline_dm(chat_id, message)
                continue
            self.handle_dm_message(
                chat, message, source="resync",
                allow_fingerprints=allow_fps)

    def handle_event(self, event, payload):
        if not self.robot_enabled():
            return
        if event == "_connected":
            self.connection = "aberto"
            self.resync()
            return
        if event == "connection.update":
            connection = (payload or {}).get("connection", "")
            reason = str((payload or {}).get("reason") or "").lower()
            if connection == "open":
                # "open" sozinho NÃO é prova de login: conectado só após
                # leitura autenticada (resync/chats, me, poll ok).
                self.connection = "aberto"
                self.last_error = ""
                self.last_qr = None
                self.last_prompt = None
                if self._login_flow_started_at:
                    self._pause_scans_after_login()
                    self._login_flow_started_at = 0.0
                # Prova a sessão de verdade depois do open (inclusive no
                # login novo por QR); resync só marca conectado se chats ok.
                self.resync()
            elif connection == "close":
                if reason == "logged_out":
                    # O listener do TikSocket só emite close/logged_out
                    # quando a sessão do inbox caiu de verdade. Consultar
                    # /me aqui reabria a sessão do app.py (open) e
                    # reiniciava o listener em loop; para tudo na hora.
                    self.connection = "fechado"
                    self.last_qr = None
                    self.last_prompt = None
                    self.guard.on_logged_out(process="ponte-eventos")
                    self.guard.log_outbound(
                        "logged_out_confirmado", process="ponte-eventos",
                        motivo="listener_logged_out")
                else:
                    self._confirm_logged_out("ponte-eventos")
            elif connection:
                self.connection = str(connection)
            return
        if event == "qr":
            self.connection = "qr"
            self.last_prompt = None
            self.note("TikTok pediu novo login por QR — veja a página de status")
            return
        if event == "qr.status":
            return
        if event == "verify":
            self.connection = "verificacao"
            self.last_prompt = payload if isinstance(payload, dict) else None
            self.note("TikTok pediu verificação — veja a página de status")
            return
        if event == "messages.upsert":
            self._touch_online()
            if self.guard.allow_query():
                self.guard.mark_authenticated_read(process="ponte-listener")
            chat = (payload or {}).get("chat") or {}
            upsert_messages = self._sort_dm_messages(
                (payload or {}).get("messages") or [])
            self._seen_carona(str(chat.get("id") or ""), upsert_messages)
            for message in upsert_messages:
                if isinstance(message, dict) and message.get("from_me"):
                    self._confirm_echo(chat, message)
                delivered = self.handle_dm_message(chat, message)
                if delivered:
                    self.caixinha_publish(chat, message)
                if isinstance(message, dict):
                    chat_id = str(chat.get("id") or message.get("chat_id") or "")
                    if chat_id and message.get("from_me"):
                        self._human_replied(chat_id, message.get("text"))
                    elif chat_id and delivered:
                        self._schedule_auto_message(
                            chat_id,
                            episode=self._dm_episode(chat_id, message),
                            text=message.get("text") or "",
                            identifiers=(chat.get("name"),))
            return
        if event == "chats.update":
            # O listener do TikSocket relê as conversas a cada ~25s; cada
            # rodada bem-sucedida é leitura autenticada de verdade. Sem
            # isso o status expirava em 10 min parado e a página pedia QR
            # mesmo com a sessão aberta.
            self._touch_online()
            if self.guard.allow_query():
                self.guard.mark_authenticated_read(process="ponte-listener")
            return
        # comments.upsert só existe para comentários feitos por nós mesmos.
        # Comentários de outras pessoas chegam pelo poll de 5 min.

    def resync(self, force=False):
        """Depois de (re)conectar, busca o que chegou enquanto estava fora.

        Coalescido: open/_connected repetidos não disparam resync em
        rajada (era DM antiga reentregue e leitura longa segurando a
        página, estourando a fila do envio). Um por vez, no máximo a
        cada 30 s, e para se um envio começar no meio.
        """
        if not self.robot_enabled() or not self.guard.allow_query():
            return
        if not self._resync_lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if not force and now - self._last_resync_at < 30:
                return
            if not force and now < self._resync_next_at:
                return  # backoff de falha: sem martelar sem sessão
            if self._resync_once():
                self._last_resync_at = now
                self._resync_failures = 0
                self._resync_next_at = 0.0
            else:
                # Falha também conta: antes o carimbo só andava no
                # sucesso e cada poll tentava de novo (502 a cada
                # poucos segundos). Espera dobra até o teto de 5 min;
                # logged_out já para tudo pela trava.
                self._last_resync_at = now
                self._resync_failures += 1
                espera = min(300, 30 * (2 ** (self._resync_failures - 1)))
                self._resync_next_at = now + espera
        finally:
            self._resync_lock.release()

    def _resync_once(self):
        try:
            chats = self.tiktok.chats()
        except Exception as exc:  # noqa: BLE001
            if self._guard_logged_out(exc, "ponte-resync"):
                self.note("Sessão caiu (logged_out) no resync: consultas paradas")
                return False
            self.note(f"Não consegui listar as conversas para sincronizar: {exc}")
            return False
        if isinstance(chats, list):
            # Leitura autenticada de verdade: só agora pode ser Conectado.
            self.guard.mark_authenticated_read(process="ponte-resync")
            self._disconnect_alert_sent = False
            self._touch_online()
        if not isinstance(chats, list):
            return False
        # Todo mundo aguardando resposta entra na automática de espera.
        self.scan_auto_message_backlog(chats, throttle=True)
        for chat in chats:
            if self._sends_active > 0:
                break
            if not isinstance(chat, dict) or not chat.get("id"):
                continue
            if not self._chat_has_news(chat):
                # Sem novidade: guarda a assinatura para a próxima
                # mudança de prévia/data denunciar mensagem nova
                # mesmo já lida no celular.
                self._remember_chat_signature(chat)
                continue
            chat_id = chat.get("id")
            try:
                messages = self.tiktok.messages(chat_id)
            except Exception as exc:  # noqa: BLE001
                if self._guard_logged_out(exc, "ponte-resync"):
                    return
                self.note(f"Não consegui ler as mensagens de {chat_id}: {exc}")
                continue
            messages = self._sort_dm_messages(messages)
            self._seen_carona(str(chat_id), messages)
            candidates, allow_fps = self._resync_candidates(
                chat, messages,
                preview_hint=("" if chat.get("unread")
                              else str(chat.get("preview") or "")))
            stamps = self._dm_effective_stamps(messages)
            for index, message in enumerate(messages):
                if message.get("from_me"):
                    self._confirm_echo(chat, message)
                    continue
                if index not in candidates:
                    # Histórico anterior à fronteira conhecida: só
                    # registra os aliases, nunca entrega de novo. Era
                    # assim que uma mensagem antiga (entregue por outra
                    # ponte/versão, sem registro nesta base, ou com id
                    # instável) reaparecia entre as novas. Sem horário
                    # não registra definitivo: leitura futura com
                    # horário ainda pode entregar.
                    if stamps[index] is not None:
                        self._baseline_dm(str(chat_id), message)
                    continue
                self.handle_dm_message(
                    chat, message, source="resync",
                    allow_fingerprints=allow_fps)
            self._remember_chat_signature(chat)
        # Primeira sincronização boa desta subida fecha a janela de
        # recuperação: daqui para frente volta a regra das 24 h.
        if self._catchup_pending and self._sends_active == 0:
            self._catchup_pending = False
            self.note(
                "Recuperação do período desligado concluída: o que "
                "chegou enquanto o robô estava fora já foi buscado")
        return True

    def _resync_candidates(self, chat, messages, preview_hint=""):
        """Índices que o resync pode entregar; o resto é histórico.

        messages() devolve a conversa inteira (antiga -> nova), não só
        o que chegou enquanto estava fora. Entregar qualquer
        desconhecida injeta mensagem velha no meio das novas quando o
        registro local não a conhece (outra ponte/versão entregou, base
        nova, id/fingerprint instável entre leituras).

        Fronteira: a última mensagem recebida já conhecida (id ou
        fingerprint) é a âncora — tudo até ela é histórico, só o que
        vem depois é candidato (backlog legítimo continua entrando,
        mesmo repetindo texto de mensagem antiga). Sem âncora nenhuma
        (conversa vista pela primeira vez, ex.: solicitação antiga
        aceita), só a cauda recente entra: contador de não lidas ou,
        sem contador (unread é só sim/não no TikSocket), as últimas
        5 recebidas — nunca o histórico inteiro como se fosse hoje.

        Antiga de verdade (horário original há mais de 24 h, ou antes
        da fronteira registrada) nunca é candidata: o ATTO carimbaria
        a hora da entrega e ela pareceria de hoje (caso 2026-12-28,
        antigas carimbadas 22:02). Fica registrada como histórico,
        com evento visível, e só o que vem depois entra.
        """
        chat_id = str(chat.get("id") or "")
        incoming = [i for i, m in enumerate(messages)
                    if not m.get("from_me") and self._dm_ids(m)]
        anchor = None
        seen_fps = set()
        for index in incoming:
            message = messages[index]
            fps = self._dm_fingerprints(chat_id, message)
            known_ids = self._dm_ids(message) + fps
            # Repetição legítima do mesmo texto/minuto aparece duas
            # vezes na lista com ids diferentes: a segunda não vira
            # âncora só pelo fingerprint igual ao da primeira.
            repeated_in_list = bool(seen_fps.intersection(fps))
            seen_fps.update(fps)
            if repeated_in_list and not any(
                    self.store.was_delivered("dm", x)
                    for x in self._dm_ids(message)):
                continue
            if any(self.store.was_delivered("dm", x) for x in known_ids):
                anchor = index
        if anchor is not None:
            candidates = {i for i in incoming if i > anchor}
        else:
            unread = chat.get("unread")
            if isinstance(unread, bool):
                unread = None
            elif isinstance(unread, str) and unread.strip().isdigit():
                unread = int(unread.strip())
            hint = self._norm_text(preview_hint)
            hinted = [i for i in incoming
                      if hint and self._norm_text(
                          messages[i].get("text")) == hint]
            if hinted:
                # Prévia mudou e conversa já lida: a nova é a última
                # que casa com a prévia; o resto é histórico.
                candidates = {hinted[-1]}
            elif isinstance(unread, int) and unread >= 1:
                candidates = set(incoming[-unread:])
            elif self._catchup_pending:
                # Sem âncora mas voltando de período desligado: tudo
                # que chegou dentro da janela entra, não só as
                # últimas 5 — noite inteira não pode perder DM.
                stamps_all = self._dm_effective_stamps(messages)
                cutoff_all = self._dm_hold_cutoff()
                candidates = {
                    i for i in incoming
                    if stamps_all[i] is not None
                    and stamps_all[i] >= cutoff_all} or set(incoming[-5:])
            else:
                candidates = set(incoming[-5:])
        stamps = self._dm_effective_stamps(messages)
        frontier = self.store.get_dm_frontier(chat_id)
        cutoff = self._dm_hold_cutoff()
        held = []
        held_no_stamp = []
        for index in sorted(candidates):
            stamp = stamps[index]
            if stamp is None and anchor is None:
                # Sem horário confiável e sem posição depois da última
                # conhecida, aparecer agora não prova que é nova.
                held_no_stamp.append(index)
            elif stamp is not None and (
                    stamp < cutoff
                    or (frontier is not None and (
                        stamp < frontier
                        or (stamp == frontier and anchor is None)))):
                # Fronteira da Gleice: só a próxima DEPOIS da última
                # conhecida entra; anterior/igual é histórico. Igual
                # só entra com posição depois da âncora, porque o
                # horário do TikTok tem precisão de minuto.
                held.append(index)
        if held_no_stamp:
            candidates -= set(held_no_stamp)
            self.guard.log_outbound(
                "historico_sem_horario_segurado",
                quantidade=len(held_no_stamp),
                chat_tail=chat_id[-4:])
            self.note(
                f"{len(held_no_stamp)} mensagem(ns) sem horário "
                f"confiável de {chat.get('name') or chat_id} "
                "segurada(s): não entram como novas só por "
                "aparecerem agora")
        if held:
            candidates -= set(held)
            unknown_held = [
                i for i in held
                if not any(self.store.was_delivered("dm", x) for x in
                           self._dm_ids(messages[i]))]
            if unknown_held:
                self.guard.log_outbound(
                    "historico_antigo_segurado",
                    quantidade=len(unknown_held),
                    chat_tail=chat_id[-4:])
                self.note(
                    f"Histórico antigo segurado: {len(unknown_held)} "
                    f"mensagem(ns) antiga(s) de {chat.get('name') or chat_id} "
                    "registrada(s) sem entrar no ATTO como se fosse de "
                    "hoje; só mensagem nova depois da fronteira entra")
        # Fingerprint de mensagem do histórico não barra candidata
        # depois da fronteira repetindo o mesmo texto ("oi" de novo é
        # mensagem nova legítima; a posição na conversa prova). Já
        # fingerprint conhecido fora deste histórico continua
        # barrando replay com id instável.
        allow_fps = set()
        for index in incoming:
            if index not in candidates:
                allow_fps.update(
                    self._dm_fingerprints(chat_id, messages[index]))
        return candidates, allow_fps

    def _baseline_dm(self, chat_id, message):
        """Registra id/fingerprint de histórico sem entregar."""
        ids = self._dm_ids(message)
        if not ids or not chat_id:
            return
        aliases = ids + self._dm_fingerprints(chat_id, message)
        self.store.mark_history_baseline("dm", aliases)
        stamp = self._dm_stamp(message)
        if stamp:
            self.store.set_dm_frontier(chat_id, float(stamp))

    # -- DM chegando ------------------------------------------------------

    @staticmethod
    def _dm_ids(message):
        ids = []
        for key in ("id", "server_id", "message_id", "msg_id",
                    "messageId", "server_msg_id"):
            value = str((message or {}).get(key) or "").strip()
            if value and value not in ids:
                ids.append(value)
        return ids

    @staticmethod
    def _dm_stamp(message):
        """Horário canonicalizado (epoch em segundos) ou "".

        O mesmo instante pode vir em segundos, milissegundos ou ISO
        conforme a leitura (ao vivo x resync); cru no fingerprint,
        cada formato gerava um fingerprint diferente e o replay
        passava. Formato não reconhecido (ex.: rótulo relativo) é
        instável por natureza: fica fora, como se não houvesse.
        """
        # "at" é o horário original que o TikSocket devolve (epoch,
        # precisão de minuto, do separador da conversa). Ele era
        # ignorado: fingerprint/visto/ordem ficavam sem horário.
        for key in ("at", "created_at", "timestamp", "time", "ts",
                    "sent_at"):
            value = (message or {}).get(key)
            if value in (None, ""):
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                try:
                    moment = datetime.fromisoformat(
                        str(value).replace("Z", "+00:00"))
                except ValueError:
                    return ""
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                return str(int(moment.timestamp()))
            while number > 1e11:  # ms/us -> s
                number /= 1000
            return str(int(number)) if number > 0 else ""
        return ""

    @classmethod
    def _dm_fingerprint(cls, chat_id, message, stamp=None):
        if stamp is None:
            stamp = cls._dm_stamp(message)
        raw = chr(31).join((
            str(chat_id or ""), str((message or {}).get("kind") or "text"),
            " ".join(str((message or {}).get("text") or "").split()).lower(),
            stamp))
        return "fp:" + hashlib.sha256(raw.encode()).hexdigest()

    @classmethod
    def _dm_fingerprints(cls, chat_id, message):
        """Fingerprint atual + o legado (horário cru), se diferente.

        Bases já gravadas guardam o fingerprint com o horário como
        veio; reconhecer os dois evita que a troca de formato, por si
        só, ressuscite replay de mensagem já entregue.
        """
        fingerprints = [cls._dm_fingerprint(chat_id, message)]
        # Legado sem horário: bases gravadas quando "at" (único
        # horário do TikSocket) era ignorado. Só nesse caso, para
        # repetição legítima do mesmo texto em outro dia não cair.
        if (message or {}).get("at") not in (None, "") and not any(
                (message or {}).get(key) not in (None, "")
                for key in ("created_at", "timestamp", "time", "ts",
                            "sent_at")):
            no_stamp = cls._dm_fingerprint(chat_id, message, stamp="")
            if no_stamp not in fingerprints:
                fingerprints.append(no_stamp)
        for key in ("at", "created_at", "timestamp", "time", "ts",
                    "sent_at"):
            if (message or {}).get(key) not in (None, ""):
                legacy = cls._dm_fingerprint(
                    chat_id, message, stamp=str(message[key]))
                if legacy not in fingerprints:
                    fingerprints.append(legacy)
                break
        return fingerprints

    # Mensagem original mais velha que isto não entra no ATTO como
    # se fosse de agora (o ATTO carimba a hora da criação): fica
    # registrada como histórico, com evento visível, e só o que vem
    # depois da fronteira entra. Caso 2026-12-28: antigas de dias
    # atrás caíram carimbadas 22:02 e ela respondeu achando que era
    # de hoje.
    OLD_DM_HOLD_SECONDS = 24 * 3600
    # Recuperação offline: margem antes do último sinal de vida e
    # teto de quantos dias para trás a recuperação alcança.
    CATCHUP_MARGIN_SECONDS = 5 * 60
    CATCHUP_MAX_SECONDS = 7 * 24 * 3600

    @classmethod
    def _dm_effective_stamps(cls, messages):
        """Horário original por mensagem, herdando o do bloco.

        O TikTok só carimba alguns separadores (precisão de minuto);
        mensagem agrupada sem horário herda o último conhecido, e as
        primeiras sem horário herdam o primeiro conhecido seguinte.
        """
        stamps = []
        last = None
        for message in messages:
            stamp = cls._dm_stamp(message)
            value = float(stamp) if stamp else None
            if value is not None:
                last = value
            stamps.append(value if value is not None else last)
        first = next((s for s in stamps if s is not None), None)
        return [s if s is not None else first for s in stamps]

    @classmethod
    def _sort_dm_messages(cls, messages):
        """Ordem cronológica original estável.

        Ordena pelo horário original efetivo e, no empate (mesmo
        minuto/sem horário), mantém a ordem da conversa como veio
        do TikTok. Sem horário nenhum, não mexe em nada.
        """
        messages = [m for m in (messages or []) if isinstance(m, dict)]
        stamps = cls._dm_effective_stamps(messages)
        if all(s is None for s in stamps):
            return messages
        return [m for _, m in sorted(
            enumerate(messages),
            key=lambda pair: (stamps[pair[0]] or 0, pair[0]))]

    def _is_old_dm(self, message, now=None):
        stamp = self._dm_stamp(message)
        if not stamp:
            return False
        return float(stamp) < self._dm_hold_cutoff(now=now)

    @classmethod
    def _dm_episode(cls, chat_id, message):
        ids = cls._dm_ids(message)
        return ids[0] if ids else cls._dm_fingerprint(chat_id, message)

    def handle_dm_message(self, chat, message, source="live",
                          allow_fingerprints=()):
        """Entrega serializada por conversa (ordem estável)."""
        chat_id = ""
        if isinstance(message, dict):
            chat_id = str((chat or {}).get("id")
                          or message.get("chat_id") or "")
        if not chat_id:
            return self._handle_dm_message(
                chat, message, source=source,
                allow_fingerprints=allow_fingerprints)
        with self._dm_chat_locks_guard:
            if len(self._dm_chat_locks) > 500:
                self._dm_chat_locks = {
                    k: v for k, v in self._dm_chat_locks.items()
                    if v.locked() or k == chat_id}
            lock = self._dm_chat_locks.setdefault(
                chat_id, threading.Lock())
        with lock:
            return self._handle_dm_message(
                chat, message, source=source,
                allow_fingerprints=allow_fingerprints)

    def _handle_dm_message(self, chat, message, source="live",
                           allow_fingerprints=()):
        """Entrega uma DM uma única vez. Devolve True só se entregou
        agora (replay/duplicata devolve False e não agenda nada)."""
        if not isinstance(message, dict):
            return False
        if message.get("from_me"):
            return False
        ids = self._dm_ids(message)
        msg_id = ids[0] if ids else ""
        if not msg_id:
            return False
        chat_id = str(chat.get("id") or message.get("chat_id") or "")
        if not chat_id:
            return False
        fingerprints = self._dm_fingerprints(chat_id, message)
        # Ao vivo, texto repetido legítimo ("oi" de novo) entrega: só
        # os ids barram. No resync (replay de histórico), fingerprint
        # também barra — id instável entre leituras não duplica.
        check_fps = [fp for fp in fingerprints
                     if fp not in set(allow_fingerprints or ())]
        check_ids = ids + (check_fps if source == "resync" else [])
        if any(self.store.was_delivered("dm", x) for x in check_ids):
            # Grava aliases para o próximo replay cair em qualquer id.
            self.store.claim_delivered("dm", check_ids, ids + fingerprints)
            return False
        _stamp_raw = self._dm_stamp(message)
        stamp = float(_stamp_raw) if _stamp_raw else None
        frontier = self.store.get_dm_frontier(chat_id)
        if self._is_old_dm(message) or (
                stamp and frontier is not None and stamp < frontier):
            # Antiga desconhecida (replay/histórico/solicitação velha)
            # ou anterior à fronteira da última conhecida:
            # registra como histórico com a data original na fronteira
            # e NÃO injeta no ATTO carimbada de agora, nem dispara
            # automática/notificação como nova.
            self._baseline_dm(chat_id, message)
            self.guard.log_outbound(
                "historico_antigo_segurado", quantidade=1,
                chat_tail=chat_id[-4:])
            self.note(
                "Histórico antigo segurado: mensagem antiga de "
                f"{chat.get('name') or chat_id} registrada sem entrar "
                "no ATTO como se fosse de hoje")
            return False
        kind = message.get("kind") or "text"
        text = (message.get("text") or "").strip()
        attachments = []
        if kind == "image" and message.get("image"):
            data = self._download_image(message.get("image"))
            if data:
                attachments.append(("imagem.jpg", "image/jpeg", data))
            if not text:
                text = "[imagem]"
        elif kind == "sticker":
            text = text or "[figurinha]"
        elif kind == "video_share":
            text = text or "[vídeo compartilhado]"
        elif kind == "unsupported":
            text = text or "[mensagem não suportada pelo robô]"
        if not text and not attachments:
            return False
        if not self.has_inbox():
            # Sem caixa cadastrada: aguarda, sem marcar como entregue.
            self.note(f"DM {msg_id} aguardando: nenhuma caixa cadastrada ainda")
            return False
        # Reserva atômica: SSE + resync concorrentes não entregam a
        # mesma DM duas vezes; falha na entrega libera para tentar de novo.
        if not self.store.claim_delivered(
                "dm", check_ids, ids + fingerprints):
            return False
        name = str(chat.get("name") or message.get("author_nickname")
                   or "TikTok").strip() or "TikTok"
        username = str(chat.get("username") or chat.get("author")
                       or message.get("author") or "").strip().lstrip("@")
        source_id = f"tiktok-chat-{chat_id}"
        try:
            self.chatwoot.ensure_contact(
                source_id, name,
                avatar_url=chat.get("avatar") or None,
                custom_attributes=(
                    {"tiktok_username": username} if username else None))
            display_id = self.store.get_conversation(chat_id)
            if not display_id:
                display_id = self.chatwoot.ensure_conversation(
                    source_id,
                    {"tiktok_tipo": "dm", "tiktok_chat_id": chat_id,
                     "tiktok_username": username})
                if display_id:
                    self.store.save_conversation(
                        chat_id, source_id, display_id)
            if not display_id:
                raise RuntimeError("Chatwoot não devolveu a conversa")
            created = self.chatwoot.create_message(
                source_id, display_id, text,
                echo_id=f"tiktok-dm-{msg_id}",
                attachments=attachments or None)
            chatwoot_id = created.get("id") if isinstance(created, dict) else None
            self.store.confirm_delivered(
                "dm", ids + fingerprints, chatwoot_id)
        except Exception as exc:  # noqa: BLE001 - tenta de novo depois
            self.store.release_delivered("dm", check_ids)
            self.counters["erro"] += 1
            self.last_error = str(exc)
            self.note(f"Falha ao entregar DM {msg_id}: {exc}")
            return False
        if stamp:
            # Fronteira avança para a última conhecida entregue.
            self.store.set_dm_frontier(chat_id, stamp)
        self.counters["dm_recebida"] += 1
        self.last_dm_at = self._now()
        self.record_message("recebida", chat_id, text, name)
        self.note(f"DM entregue no Chatwoot ({msg_id})")
        # Visto fase 1: ela respondeu nesta conversa, então viu as
        # nossas saídas entregues antes dela. Nunca trava nem desfaz
        # o recebimento se o PATCH read falhar.
        try:
            self._mark_seen_from_reply(chat_id, display_id, message,
                                       source=source)
        except Exception as exc:  # noqa: BLE001 - visto nunca trava DM
            self.note(f"Não consegui marcar o visto no ATTO: {exc}")
        return True

    def _download_image(self, url):
        try:
            return self.tiktok.download(url)
        except Exception as exc:  # noqa: BLE001
            self.note(f"Não consegui baixar a imagem da DM ({url}): {exc}")
            return None

    # -- prioridade de envio ---------------------------------------------

    def _send_begin(self):
        with self._send_priority:
            self._sends_active += 1

    def _send_end(self):
        with self._send_priority:
            self._sends_active = max(0, self._sends_active - 1)
            self._send_priority.notify_all()

    def _wait_scan_turn(self, what):
        """Varredura espera o envio terminar; nunca o contrário."""
        started = time.monotonic()
        with self._send_priority:
            while self._sends_active > 0 and not self._stop.is_set():
                self._send_priority.wait(timeout=1.0)
        waited = time.monotonic() - started
        if waited >= 1.0:
            self.guard.log_outbound(
                "varredura_pausada_envio", tipo=what,
                espera_s=round(waited, 1),
            )
        return not self._stop.is_set()

    # -- comentários (painel liga; ATTO conforme filtro dela) ------------

    def _comment_auto_panel_enabled(self):
        stored = self.store.get_state("comment_auto_enabled")
        if stored is not None:
            return stored == "1"
        return bool(getattr(self.config, "comment_auto_enabled", False))

    @property
    def comments_enabled(self):
        # Leitura de comentários é SEMPRE viva (pedido 2026-12-29):
        # automática desligada só não responde sozinho, nunca esconde
        # comentário chegando. COMMENTS_ENABLED=false não trava mais
        # nem a leitura nem a aba.
        return True

    @property
    def comment_auto_enabled(self):
        return self._comment_auto_panel_enabled()

    COMMENT_BACKLOG_MAX_DAYS = 30
    # Correção dela (2026-12-31): NÃO varrer vídeos. Só ficar de
    # olho na página de comentários do TikTok Studio, leve.
    # Notificações só de reserva; abrir
    # vídeo por vídeo consumiu a memória do computador dela.
    COMMENT_SCAN_MAX_POSTS = 0
    COMMENT_SCAN_BATCH = 0
    COMMENT_NOTIFICATION_COUNT = 20
    COMMENT_STUDIO_COUNT = 20
    COMMENT_BACKLOG_PAUSE_AT = 100
    COMMENT_SLOW_SCAN_SECONDS = 45.0
    COMMENT_RESOURCE_PAUSE_SECONDS = 1800.0

    @staticmethod
    def _normalize_comment_period(value):
        """0/1/7/30 dias, ou None = ainda não escolheu (sem padrão)."""
        if value in (None, ""):
            return None
        try:
            days = int(float(value))
        except (TypeError, ValueError):
            return None
        return days if days in (0, 1, 7, 30) else None

    def _ensure_comment_frontier(self):
        """Fronteira da primeira leitura de comentários.

        Antes dela é backlog/antigo; depois é comentário novo. Base
        antiga já bootstrapped sem fronteira: fronteira 0 (a primeira
        varredura já passou, o que aparecer é novo).
        """
        raw = self.store.get_state("comments_frontier_at")
        if raw is not None:
            try:
                return float(raw)
            except (TypeError, ValueError):
                pass
        frontier = 0.0 if self._comments_bootstrapped else time.time()
        self.store.set_state("comments_frontier_at", str(frontier))
        return frontier

    @staticmethod
    def _comment_field(comment, *keys):
        for key in keys:
            value = (comment or {}).get(key)
            if value not in (None, ""):
                return str(value)
        return ""

    @classmethod
    def _comment_stamp(cls, comment):
        # Campo real do TikSocket (models.Comment): "created"
        # (epoch de create_time). Sem ler esse campo, todo
        # comentário ficava sem data: período/antigo/fronteira
        # decidiam no escuro.
        merged = dict(comment or {})
        for key in ("created", "create_time", "created_time"):
            if merged.get(key) not in (None, ""):
                merged.setdefault("at", merged[key])
                break
        stamp = cls._dm_stamp(merged)
        return float(stamp) if stamp else None

    def _comment_has_own_reply(self, comment):
        """Resposta nossa já existe na thread deste comentário?

        O TikSocket atual não expõe as respostas do comentário de
        forma conhecida; se algum campo vier (replies/thread/flags),
        conferimos procurando nossa conta. Sem campo, quem manda é o
        banquinho (já respondidos) — sem fingir certeza.
        """
        if not isinstance(comment, dict):
            return False
        for key in ("replied_by_me", "has_my_reply", "answered_by_me",
                    "is_answered", "has_reply_from_me"):
            if comment.get(key) in (True, 1, "1", "true"):
                return True
        mine = str(self._my_username or "").strip().lstrip("@").lower()
        for key in ("replies", "thread", "answers", "children",
                    "reply_list", "sub_comments"):
            replies = comment.get(key)
            if isinstance(replies, dict):
                replies = (replies.get("comments")
                           or replies.get("items") or [])
            if not isinstance(replies, list):
                continue
            for reply in replies:
                if not isinstance(reply, dict):
                    continue
                if reply.get("from_me") or reply.get("is_self") \
                        or reply.get("self"):
                    return True
                author = self._comment_field(
                    reply, "author", "username", "unique_id")
                if mine and author.strip().lstrip("@").lower() == mine:
                    return True
        return False

    def _comment_trigger(self, text, settings):
        from .config import parse_keywords
        from .triggers import match_trigger
        keywords = settings.get("comment_auto_keywords") or []
        if not keywords:
            # Só para classificar/mostrar aguardando: as palavras de
            # exemplo da tela. Responder continua exigindo ligar a
            # automática (aí elas viram efetivas, igual salvar no
            # Fluxo); sem isso, "quero" caía em sem gatilho e o
            # backlog dela ficava invisível.
            keywords = parse_keywords(
                settings.get("comment_auto_keywords_display_text") or "")
        return match_trigger(
            text, settings.get("comment_trigger_type"), keywords,
            settings.get("comment_trigger_regex"))

    def _comment_within_period(self, record, period_days, now=None):
        if period_days is None:
            return False
        now = time.time() if now is None else float(now)
        if float(period_days) <= 0:
            return bool(record.get("after_frontier"))
        stamp = record.get("comment_at") or record.get("first_seen_at")
        return bool(stamp and stamp >= now - float(period_days) * 86400)

    def _load_comment_progress(self):
        try:
            raw = self.store.get_state("comments_last_scan")
            data = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _save_comment_progress(self):
        try:
            self.store.set_state(
                "comments_last_scan",
                json.dumps(self._comment_progress, ensure_ascii=False))
        except Exception:  # noqa: BLE001 - progresso nunca derruba
            pass

    def _comment_progress_update(self, **fields):
        self._comment_progress.update(fields)
        self._save_comment_progress()

    def comment_read_status(self):
        now = time.time()
        progress = dict(self._comment_progress or {})
        return {
            "reading": bool(self._comment_reading),
            "error": self._comment_read_error,
            "last_ok_at": self._comment_read_last_ok_at
            or progress.get("finished_at") or None,
            "retry_in_seconds": max(
                0, int(self._comment_read_next_retry_at - now))
            if self._comment_read_next_retry_at > now else 0,
            "failures": self._comment_read_failures,
            "resource_paused": bool(
                self._comment_resource_paused_until > now),
            "resource_paused_until": (
                self._comment_resource_paused_until or None),
            "resource_pause_reason": (
                self._comment_resource_pause_reason
                if self._comment_resource_paused_until > now else ""),
            # Progresso/resultado da varredura, sempre visível na aba.
            "progress": progress,
            "videos_total": int(progress.get("videos_total") or 0),
            "videos_done": int(progress.get("videos_done") or 0),
            "videos_failed": int(progress.get("videos_failed") or 0),
            "comments_found": int(progress.get("comments_found") or 0),
            "notifications_found": int(
                progress.get("notifications_found") or 0),
            "comments_from_notifications": int(
                progress.get("comments_from_notifications") or 0),
            "studio_found": int(progress.get("studio_found") or 0),
            "comments_from_studio": int(
                progress.get("comments_from_studio") or 0),
            "comment_source": progress.get("source") or "",
            "studio_error": progress.get("studio_error") or "",
            "started_at": progress.get("started_at"),
            "finished_at": progress.get("finished_at"),
            "video_errors": list(progress.get("video_errors") or []),
        }

    # -- comentários no ATTO (escolha dela, separada da automática) -----

    TIKTOK_STUDIO_COMMENTS_URL = (
        "https://www.tiktok.com/tiktokstudio/comment")

    def set_comment_atto_filter(self, filtro):
        """Salva o filtro de comentários no ATTO pela aba Comentários.

        Mesma verdade do Fluxo/Automação. Ao escolher um filtro que
        envia, entrega no máximo 20 já registrados elegíveis, sem
        despejar histórico antigo/já respondido.
        """
        from .config import normalize_comment_atto_filter
        filtro = normalize_comment_atto_filter(filtro)
        if filtro is None:
            raise ValueError(
                "escolha quais comentários vão para o ATTO: não "
                "enviar, todos, só com palavra-chave ou só aguardando "
                "resposta")
        self.store.set_state("comment_atto_filter", filtro)
        delivered = 0
        if filtro != "nao_enviar":
            delivered = self._deliver_existing_comments_to_atto(limit=20)
        self.note(
            f"Comentários no ATTO: filtro={filtro}, "
            f"{delivered} já registrado(s) entregue(s) agora")
        return self.caixinha_settings()

    def _comment_atto_eligible(self, record, settings=None, now=None):
        """Filtro + período: antigo/respondido nunca despeja."""
        settings = settings or self.caixinha_settings()
        filtro = settings.get("comment_atto_filter")
        if filtro in (None, "nao_enviar"):
            return False
        if not record or record.get("state") in (
                "respondido", "antigo", "ignorado"):
            return False
        if filtro == "palavra_chave" and not record.get("has_trigger"):
            return False
        if filtro == "aguardando" and record.get("state") not in (
                "aguardando", "falha"):
            return False
        if record.get("after_frontier"):
            return True
        # Backlog só dentro do período que ela escolheu ao ligar.
        # Sem período ou "só daqui para frente", histórico não entra
        # no ATTO como se fosse novo.
        period = settings.get("comment_auto_period_days")
        return bool(period and float(period) > 0
                    and self._comment_within_period(
                        record, period, now=now))

    def _deliver_existing_comments_to_atto(self, limit=20):
        settings = self.caixinha_settings()
        if settings.get("comment_atto_filter") in (None, "nao_enviar"):
            return 0
        delivered = 0
        for record in self.store.comment_inbox_list(
                "todos", limit=200,
                period_days=settings.get("comment_auto_period_days")):
            if delivered >= max(1, min(int(limit or 20), 20)):
                break
            if self._maybe_deliver_comment_to_atto(
                    record, settings=settings):
                delivered += 1
        return delivered

    def _maybe_deliver_comment_to_atto(self, record, comment=None,
                                       settings=None):
        """Cria conversa separada de comentário no ATTO, uma vez só."""
        settings = settings or self.caixinha_settings()
        if not self._comment_atto_eligible(record, settings=settings):
            return False
        if not self.has_inbox():
            self.note(
                "Comentário aguardando caixa do ATTO para aparecer; "
                "nenhuma caixa cadastrada ainda")
            return False
        comment_id = str(record["comment_id"])
        existing_display = self.store.get_comment_conversation(comment_id)
        if existing_display:
            return False
        # Reserva atômica no banquinho: releitura/reinício não duplica.
        claim_key = f"comment-atto:{comment_id}"
        if not self.store.claim_delivered(
                "comment_atto", [claim_key], [claim_key]):
            return False
        username = str(record.get("author") or "").strip().lstrip("@")
        nickname = str(record.get("nickname") or "").strip()
        name = nickname or (f"@{username}" if username else "TikTok")
        source_id = (
            f"tiktok-user-{username.lower()}" if username
            else f"tiktok-comment-{comment_id}")
        post_id = str(record.get("post_id") or "")
        post_url = str(record.get("post_url") or "")
        comment_url = str(record.get("comment_url") or "")
        open_url = comment_url or post_url or \
            self.TIKTOK_STUDIO_COMMENTS_URL
        avatar_url = str(record.get("avatar_url") or "") or None
        if comment and not avatar_url:
            avatar_url = self._comment_field(
                comment, "avatar", "avatar_url", "author_avatar") or None
        attrs = {
            "tiktok_kind": "comment",
            "tiktok_tipo": "comentario",
            "tiktok_username": username,
            "tiktok_comment_id": comment_id,
            "tiktok_post_id": post_id,
            "tiktok_post_url": post_url,
            "tiktok_comment_url": comment_url,
            "tiktok_studio_comments_url":
                self.TIKTOK_STUDIO_COMMENTS_URL,
            "tiktok_open_url": open_url,
            # Contrato ATTO: sugestão da IA é rascunho, nunca
            # mensagem enviada sem ela aprovar/editar.
            "tiktok_ai_suggestion_requires_approval": "true",
            "tiktok_ai_suggestion_mode": "draft_only",
            "tiktok_comment_like_action": "like_comment",
            "tiktok_comment_liked": (
                "true" if record.get("liked") == 1 else
                "false" if record.get("liked") == 0 else "unknown"),
        }
        lines = ["💬 Comentário no TikTok"]
        if username:
            lines.append(f"@{username}")
        lines.append(str(record.get("text") or ""))
        if record.get("caption"):
            lines.append(f"Vídeo: {record['caption']}")
        if post_url:
            lines.append(post_url)
        lines.append(
            "Abrir comentários no TikTok Studio: "
            + self.TIKTOK_STUDIO_COMMENTS_URL)
        try:
            self.chatwoot.ensure_contact(
                source_id, name, avatar_url=avatar_url,
                custom_attributes={
                    "tiktok_username": username,
                    "tiktok_kind": "comment",
                })
            created = self.chatwoot.create_conversation(source_id, attrs)
            display_id = created.get("id") if isinstance(
                created, dict) else None
            if not display_id:
                raise RuntimeError("ATTO não devolveu a conversa")
            self.store.save_comment_conversation(
                comment_id, display_id, post_id)
            self.store.save_display_map(display_id, source_id)
            message = self.chatwoot.create_message(
                source_id, display_id, "\n".join(lines),
                echo_id=f"tiktok-comment-{comment_id}"[:120])
            message_id = message.get("id") if isinstance(
                message, dict) else None
            self.store.confirm_delivered(
                "comment_atto", [claim_key], message_id)
        except Exception as exc:  # noqa: BLE001 - falha visível
            self.store.release_delivered("comment_atto", [claim_key])
            self.counters["erro"] += 1
            self.last_error = str(exc)
            self.note(
                f"Falha ao mandar comentário {comment_id} para o "
                f"ATTO: {exc}")
            return False
        self.note(
            f"Comentário entregue no ATTO em conversa separada "
            f"({comment_id}, conversa {display_id})")
        return True

    def set_comment_automation(self, enabled, period_days=None):
        """Liga/desliga comentários pela aba, mesma verdade do Fluxo.

        Grava nas mesmas chaves que Fluxo/Automação lê. Sem período
        escolhido (nem lembrado), não liga. Palavras/respostas ainda
        só no exemplo da tela viram efetivas, igual salvar no Fluxo.
        """
        settings = self.caixinha_settings()
        period = self._normalize_comment_period(
            settings.get("comment_auto_period_days")
            if period_days in (None, "") else period_days)
        if enabled and period is None:
            raise ValueError(
                "escolha de qual tempo pegar os comentários: últimas "
                "24 horas, últimos 7 dias, últimos 30 dias ou só daqui "
                "para frente — sem marcar, a automática não liga, para "
                "não responder comentário antigo sem querer")
        if enabled:
            keywords = settings.get("comment_auto_keywords") or []
            keywords_text = settings.get("comment_auto_keywords_text") or ""
            if not keywords:
                keywords_text = settings.get(
                    "comment_auto_keywords_display_text") or ""
            comment_text = settings.get("comment_auto_text") or ""
            if not comment_text:
                comment_text = settings.get(
                    "comment_auto_display_text") or ""
            if (settings.get("comment_trigger_type")
                    not in ("todas", "regex") and not keywords_text.strip()):
                raise ValueError(
                    "escreva ao menos uma palavra-chave para a "
                    "automática de comentários em Fluxo/Automação")
            if settings.get("comment_auto_mode") == "comentario" \
                    and not comment_text.strip():
                raise ValueError(
                    "escreva ao menos uma resposta para a automática "
                    "de comentários em Fluxo/Automação")
            if settings.get("comment_auto_mode") == "dm":
                for key, label in (
                        ("comment_dm_text", "mensagem que vai no DM"),
                        ("comment_dm_notice_text", "aviso no comentário")):
                    value = settings.get(key) or settings.get(
                        key.replace("_text", "_display_text")) or ""
                    if not str(value).strip():
                        raise ValueError(
                            f"escreva ao menos uma versão da {label} "
                            "em Fluxo/Automação")
                    self.store.set_state(key, str(value))
            self.store.set_state("comment_auto_keywords", keywords_text)
            self.store.set_state("comment_auto_text", comment_text)
            self.store.set_state(
                "auto_example_comment_keywords_saved", "1")
            self.store.set_state("auto_example_comment_saved", "1")
        self.store.set_state(
            "comment_auto_enabled", "1" if enabled else "0")
        if period is not None:
            self.store.set_state("comment_auto_period_days", str(period))
        self._comment_wake.set()
        self.note(
            "Automática de comentários "
            + ("ligada pela aba Comentários" if enabled
               else "desligada pela aba Comentários")
            + (f" (período: {period} dia(s))" if period is not None
               else ""))
        if enabled:
            self.request_comment_refresh(force=True)
        return self.caixinha_settings()

    def comment_panel_data(self, filtro="todos"):
        settings = self.caixinha_settings()
        period = settings.get("comment_auto_period_days")
        return {
            "filtro": filtro,
            "records": self.store.comment_inbox_list(
                filtro, period_days=period),
            "counts": self.store.comment_inbox_counts(
                period_days=period),
            "backlog_count": len(self.store.comment_backlog(
                limit=1000, period_days=period)),
            "period_days": period,
            "auto_enabled": bool(settings.get("comment_auto_enabled")),
            "atto_filter": settings.get("comment_atto_filter"),
            "dm_default_text": (
                (settings.get("comment_dm_texts") or [""])[0]
                or (settings.get("comment_dm_display_text") or "")
                .splitlines()[0] if settings.get(
                    "comment_dm_display_text") else ""),
            "macro_enabled": bool(settings.get("comment_macro_enabled")),
            "ai_configured": bool(
                settings.get("comment_ai_key_configured")
                and settings.get("comment_ai_model")),
            "ai_suggestions": {
                row["comment_id"]: self.store.get_state(
                    f"comment_ai_suggestion:{row['comment_id']}")
                for row in self.store.comment_inbox_list(
                    filtro, period_days=period)
                if self.store.get_state(
                    f"comment_ai_suggestion:{row['comment_id']}")},
            "read_status": self.comment_read_status(),
        }

    def record_comments_data(self, comments_data):
        """Ingere a leitura da aba no banquinho (conta escolhida)."""
        self._comment_auto_round_left = self._comment_auto_round_limit
        self._ensure_comment_frontier()
        for post in ((comments_data or {}).get("posts") or [])[:20]:
            if not isinstance(post, dict):
                continue
            post_id = self._comment_field(
                post, "id", "post_id", "aweme_id", "video_id")
            comments = post.get("comments") or []
            if isinstance(comments, dict):
                comments = (comments.get("comments")
                            or comments.get("items") or [])
            for comment in (comments[:20] if isinstance(comments, list) else []):
                self.handle_comment(
                    comment, post_id,
                    self._comment_field(post, "url", "share_url",
                                        "web_url") or None,
                    caption=self._comment_field(
                        post, "caption", "description", "desc", "title"))
        if not self._comments_bootstrapped:
            self._comments_bootstrapped = True
            self.store.set_state("comments_bootstrapped", "1")

    def respond_comment_backlog(self, limit=10):
        """Botão dela: responder aguardando com gatilho, em rodada.

        Respeita período escolhido, modo comentário×DM+aviso,
        curtidas, uma por pessoa/vídeo e já respondido nunca repete.
        Nada aqui roda sozinho: só pelo clique dela.
        """
        settings = self.caixinha_settings()
        period = settings.get("comment_auto_period_days")
        limit = max(1, min(int(limit or 10), 20))
        rows = self.store.comment_backlog(
            limit=limit, period_days=period)
        total = len(self.store.comment_backlog(
            limit=1000, period_days=period))
        sent = failed = skipped = 0
        for row in rows:
            comment = {
                "id": row["comment_id"], "author": row["author"],
                "author_nickname": row["nickname"], "text": row["text"],
                "at": row.get("comment_at"),
            }
            plan = self._comment_auto_plan(
                comment, row["post_id"], force=True,
                allow_retry=row["state"] == "falha")
            if not plan:
                skipped += 1
                if self.store.get_state(
                        f"comment_auto_replied:{row['comment_id']}"):
                    self.store.set_comment_state(
                        row["comment_id"], "respondido",
                        reason="já respondido (banquinho)",
                        replied_at=time.time())
                continue
            if self._send_comment_auto(plan):
                sent += 1
            else:
                failed += 1
            # Pausa curta entre envios da rodada (ritmo do TikTok).
            time.sleep(0.2)
        self.note(
            f"Backlog de comentários: {sent} respondido(s), "
            f"{failed} falha(s), {skipped} pulado(s) nesta rodada; "
            f"{max(total - sent, 0)} aguardando no período")
        return {"sent": sent, "failed": failed, "skipped": skipped,
                "total": total, "limit": limit}

    def dismiss_comment_backlog(self):
        count = self.store.dismiss_comment_backlog()
        self.store.set_state("comments_frontier_at", str(time.time()))
        self.note(
            f"Backlog de comentários deixado para trás ({count}): "
            "só daqui para frente")
        return count

    @staticmethod
    def _comment_liked_value(comment):
        if not isinstance(comment, dict):
            return None
        for key in ("liked", "is_liked", "isLiked", "has_liked",
                    "viewer_liked", "is_digged", "digged"):
            if key in comment and isinstance(comment[key], bool):
                return comment[key]
        return None

    def suggest_comment_reply(self, comment_id, draft="",
                              ai_client=None):
        """Sugestão da IA: gera/melhorando, nunca envia.

        Caixa vazia: sugere a partir do comentário. Caixa com
        texto dela: melhora a ideia mantendo o sentido. Ela vê,
        edita e só envia pelo botão Responder.
        """
        record = self.store.get_comment_inbox(comment_id)
        if not record:
            return {"ok": False, "error": "comentário não encontrado"}
        settings = self.caixinha_settings()
        api_key = (self.store.get_ai_api_key()
                   or getattr(self.config, "comment_ai_api_key", ""))
        model = settings.get("comment_ai_model") or ""
        if ai_client is None and (not api_key or not model):
            missing = []
            if not api_key:
                missing.append("a chave da IA")
            if not model:
                missing.append("o modelo da IA")
            return {"ok": False, "error": (
                "Falta configurar " + " e ".join(missing)
                + " em Fluxo/Automação → Responder com IA.")}
        draft = str(draft or "").strip()
        style = "\n".join(
            f"- {text}" for text in
            (settings.get("comment_auto_texts") or [])[:3])
        task = (
            "Melhore o rascunho dela mantendo a ideia, sem inventar "
            "outra promessa: " + draft if draft else
            "Sugira uma resposta a partir do comentário.")
        messages = [
            {"role": "system", "content": (
                "Você ajuda a responder comentários do TikTok em "
                "português do Brasil, tom simples e acolhedor. "
                "Responda só com o texto da resposta, no máximo 150 "
                "caracteres. Nunca prometa aprovação. Quando fizer "
                "sentido, chame para o WhatsApp 31 99177-7947. "
                "Exemplos do jeito dela:\n" + (style or "-"))},
            {"role": "user", "content": (
                f"Comentário de @{record.get('author') or ''}: "
                f"{record.get('text') or ''}\n"
                f"Vídeo: {record.get('caption') or ''}\n{task}")},
        ]
        client = ai_client or AiReplyClient(
            settings.get("comment_ai_provider"), api_key, model,
            settings.get("comment_ai_base_url"))
        try:
            suggestion = client.suggest(messages)
        except AiReplyError as exc:
            return {"ok": False, "error": str(exc)}
        suggestion = " ".join(str(suggestion or "").split())
        if len(suggestion) > 150:
            suggestion = suggestion[:150].rsplit(" ", 1)[0].strip()
        if not suggestion:
            return {"ok": False,
                    "error": "a IA não devolveu sugestão; tente de novo"}
        # Pendente só para preencher a caixa dela; enviar continua
        # sendo clique dela em Responder.
        self.store.set_state(
            f"comment_ai_suggestion:{comment_id}", suggestion)
        self.note(
            "Sugestão da IA pronta para conferir (nada foi enviado)")
        return {"ok": True, "suggestion": suggestion,
                "improved_draft": bool(draft)}

    def like_comment_manual(self, post_id, comment_id,
                            source="painel"):
        """Curte uma vez só; já curtido não repete."""
        comment_id = str(comment_id or "")
        post_id = str(post_id or "")
        record = self.store.get_comment_inbox(comment_id)
        if record and record.get("liked") == 1:
            return {"ok": True, "already_liked": True,
                    "message": "já curtido"}
        if (not post_id or not comment_id
                or comment_id.startswith(("notice:", "studio-sem-id:"))):
            return {"ok": False, "error": (
                "sem o id real do comentário/vídeo não dá para "
                "curtir; abra a aba de comentários do TikTok Studio")}
        if not self.robot_enabled():
            return {"ok": False, "error": "robô desligado"}
        claim = f"comment_liked:{comment_id}"
        if self.store.get_state(claim):
            if record:
                self.store.mark_comment_liked(comment_id, source)
            return {"ok": True, "already_liked": True,
                    "message": "já curtido"}
        # Reserva antes: clique duplo/reinício não curte de novo.
        self.store.set_state(claim, str(time.time()))
        try:
            self.comment_actions.like_comment(post_id, comment_id)
        except Exception as exc:  # noqa: BLE001
            self.store.set_state(claim, "")
            error = self._friendly_error(exc)
            self.note(f"Não consegui curtir o comentário: {error}")
            self._guard_logged_out(exc, "ponte-comentario-curtida")
            return {"ok": False, "error": error}
        if record:
            self.store.mark_comment_liked(comment_id, source)
        self.note("Comentário curtido")
        return {"ok": True, "already_liked": False,
                "message": "curtido"}

    def like_comment_from_atto(self, display_id=None,
                               comment_id="", post_id=""):
        """Contrato seguro para o botão Curtir no ATTO.

        Resolve pela conversa tiktok_kind=comment quando vier só
        o display_id; falha visível, idempotente, nunca DM.
        """
        if display_id and (not comment_id or not post_id):
            found = self.store.get_comment_by_display(display_id)
            if found:
                comment_id = comment_id or found.get("comment_id")
                post_id = post_id or found.get("post_id")
        result = self.like_comment_manual(
            post_id, comment_id, source="atto")
        if display_id and not result.get("ok"):
            try:
                self.chatwoot.send_message(
                    display_id,
                    "⚠️ Não consegui curtir esse comentário: "
                    + str(result.get("error") or "erro"))
            except Exception:
                pass
        return result


    def call_dm_from_comment(self, comment_id="", author="",
                             text="", source="painel",
                             display_id=None):
        """Chamar no DM quem comentou: só por clique dela.

        Texto conferido/aprovado por ela na tela. Sem @ certo ou
        sem prova do TikTok, falha visível e não manda para
        pessoa errada. Mesmo comentário nunca chama duas vezes.
        """
        text = str(text or "").strip()
        record = (self.store.get_comment_inbox(comment_id)
                  if comment_id else None)
        if display_id and not record:
            record = self.store.get_comment_by_display(display_id)
            if record:
                comment_id = record.get("comment_id") or comment_id
        author = str(author or (record or {}).get("author") or "") \
            .strip().lstrip("@")
        if not text:
            return {"ok": False, "error": "escreva a mensagem do DM"}
        if len(text) > 1000:
            return {"ok": False, "error": "mensagem do DM longa demais"}
        if not author:
            return {"ok": False, "error": (
                "sem o @ da pessoa não dá para chamar no DM sem "
                "risco de mandar para a pessoa errada")}
        if not self.robot_enabled():
            return {"ok": False, "error": "robô desligado"}
        claim = f"comment_dm_called:{comment_id or author.lower()}"
        if self.store.get_state(claim):
            return {"ok": True, "already_called": True,
                    "message": "já chamado no DM"}
        # Reserva antes: clique duplo/reinício não chama de novo.
        # client_id estável: retry do TikSocket também não duplica.
        self.store.set_state(claim, str(time.time()))
        try:
            self._send_begin()
            try:
                result = self.comment_actions.start_chat(
                    author, text,
                    client_id=f"comment-dm-{comment_id or author}"[:64])
            finally:
                self._send_end()
            proof = self._result_id(
                result, "id", "message_id", "chat_id",
                "conversation_id")
            pending = bool(isinstance(result, dict) and (
                result.get("pending")
                or (isinstance(result.get("message"), dict)
                    and result["message"].get("pending"))))
            if not proof and not pending:
                raise ValueError(
                    "o TikTok não confirmou o DM (sem prova)")
        except Exception as exc:  # noqa: BLE001
            # Falha: libera a reserva para ela tentar de novo na
            # mão; client_id estável protege contra duplicar.
            self.store.set_state(claim, "")
            error = self._friendly_error(exc)
            self.note(
                f"Chamar no DM NÃO enviado (@{author}): {error}")
            self._guard_logged_out(exc, "ponte-comentario-dm-manual")
            if display_id:
                try:
                    self.chatwoot.send_message(
                        display_id,
                        "⚠️ Não consegui chamar essa pessoa no DM: "
                        + error)
                except Exception:
                    pass
            return {"ok": False, "error": error}
        self.counters["enviada"] += 1
        self.last_send_at = self._now()
        self.note(f"DM chamado a partir do comentário (@{author}, {source})")
        return {"ok": True, "already_called": False,
                "message": "DM enviado", "username": author}

    def comment_combined_action(self, post_id, comment_id,
                                reply_text="", dm_text="",
                                author="", nickname="",
                                comment_text="", caption="",
                                post_url="", source="painel",
                                display_id=None):
        """Responder + chamar no DM + curtir, textos aprovados.

        Ordem do fluxo dela: responde o comentário, chama no DM
        e curte. Cada passo é marcado; se um falhar, os outros
        tentam e o que já foi feito nunca repete.
        """
        record = self.store.get_comment_inbox(comment_id) or {}
        author = author or record.get("author") or ""
        steps = {}
        # 1) Responder
        if record.get("state") == "respondido":
            steps["responder"] = {"ok": True, "skipped": "já respondido"}
        elif not str(reply_text or "").strip():
            steps["responder"] = {"ok": False,
                                  "error": "escreva a resposta"}
        else:
            try:
                self.reply_comment_manual(
                    post_id, comment_id, reply_text, author=author,
                    nickname=nickname, comment_text=comment_text,
                    caption=caption, post_url=post_url)
                steps["responder"] = {"ok": True}
            except Exception as exc:  # noqa: BLE001
                steps["responder"] = {
                    "ok": False, "error": self._friendly_error(exc)}
        # 2) Chamar no DM
        steps["dm"] = self.call_dm_from_comment(
            comment_id=comment_id, author=author, text=dm_text,
            source=source, display_id=display_id)
        # 3) Curtir
        steps["curtir"] = self.like_comment_manual(
            post_id, comment_id, source=source)
        ok = all(step.get("ok") for step in steps.values())
        self.note(
            "Ação combinada do comentário: "
            + ", ".join(
                f"{name}={'ok' if step.get('ok') else 'falhou'}"
                for name, step in steps.items()))
        return {"ok": ok, "steps": steps}

    def comment_action_from_atto(self, action, display_id=None,
                                 reply_text="", dm_text=""):
        """Endpoint do ATTO: curtir / chamar DM / combinado."""
        record = (self.store.get_comment_by_display(display_id)
                  if display_id else None) or {}
        if action == "like_comment":
            return self.like_comment_from_atto(display_id=display_id)
        if action == "call_dm":
            return self.call_dm_from_comment(
                comment_id=record.get("comment_id") or "",
                author=record.get("author") or "", text=dm_text,
                source="atto", display_id=display_id)
        if action == "combined":
            return self.comment_combined_action(
                record.get("post_id") or "",
                record.get("comment_id") or "",
                reply_text=reply_text, dm_text=dm_text,
                author=record.get("author") or "",
                nickname=record.get("nickname") or "",
                comment_text=record.get("text") or "",
                caption=record.get("caption") or "",
                post_url=record.get("post_url") or "",
                source="atto", display_id=display_id)
        return {"ok": False, "error": "ação desconhecida"}

    def reply_comment_manual(self, post_id, comment_id, text,
                             author="", nickname="", comment_text="",
                             caption="", post_url=""):
        """Resposta manual na aba: marca respondido, automática não repete."""
        text = str(text or "").strip()
        if not post_id or not comment_id or not text:
            raise ValueError("dados do comentário ou texto faltando")
        if str(comment_id).startswith(("notice:", "studio-sem-id:")):
            raise ValueError(
                "este comentário foi descoberto sem o id real; "
                "não respondo para não fingir nem duplicar")
        if len(text) > COMMENT_MAX_CHARS:
            raise ValueError(
                f"resposta tinha {len(text)} caracteres; o TikTok só "
                f"aceita até {COMMENT_MAX_CHARS} em comentário")
        existing = self.store.get_comment_inbox(comment_id)
        if existing and existing["state"] == "respondido":
            raise ValueError(
                "este comentário já está marcado como respondido; "
                "não envio de novo para não duplicar")
        self._send_begin()
        try:
            result = self.comment_actions.reply_comment(post_id, comment_id, text)
        finally:
            self._send_end()
        self.counters["enviada"] += 1
        self.last_send_at = self._now()
        now = time.time()
        self.store.set_state(f"comment_auto_replied:{comment_id}", str(now))
        if author:
            self.store.set_state(
                f"comment_auto_person:{post_id}:{author.lower()}",
                str(now))
        if existing is None:
            self.store.upsert_comment_inbox({
                "comment_id": comment_id, "post_id": post_id,
                "post_url": post_url, "caption": caption,
                "author": author, "nickname": nickname,
                "text": comment_text, "first_seen_at": now,
                "last_seen_at": now, "state": "respondido",
                "has_trigger": False, "reason": "respondido manual",
                "replied_at": now, "after_frontier": True})
        else:
            self.store.set_comment_state(
                comment_id, "respondido", reason="respondido manual",
                replied_at=now)
        self.store.mark_delivered("comment", comment_id, None)
        self.note(f"Resposta manual de comentário enviada ({comment_id})")
        return result

    def comment_loop(self):
        # Modo leve: em fundo só confere se ela ligou as leituras
        # pesadas; aí é no máximo 1x/hora no TikTok Studio.
        while not self._stop.is_set():
            if self.heavy_reads_enabled():
                try:
                    self.poll_comments()
                except Exception as exc:  # noqa: BLE001
                    self.note(f"Falha no poll de comentários: {exc}")
            wait = max(3600, int(getattr(
                self.config, "comment_poll_seconds", 3600) or 3600))
            retry_in = self._comment_read_next_retry_at - time.time()
            if self.heavy_reads_enabled() and 0 < retry_in < wait:
                wait = max(300, int(retry_in))
            self._comment_wake.wait(wait)
            self._comment_wake.clear()

    def _comment_scan_post_limit(self, limit_posts=None):
        """Zero sempre: não varrer vídeos (correção dela, 2026-12-31)."""
        return 0

    def _comment_resource_pause(self, reason, seconds=None):
        seconds = (self.COMMENT_RESOURCE_PAUSE_SECONDS
                   if seconds is None else float(seconds))
        self._comment_resource_paused_until = time.time() + seconds
        self._comment_resource_pause_reason = str(reason or "")
        self._comment_read_next_retry_at = (
            self._comment_resource_paused_until)
        try:
            self.store.set_state(
                "comments_resource_paused_until",
                str(self._comment_resource_paused_until))
            self.store.set_state(
                "comments_resource_pause_reason",
                self._comment_resource_pause_reason)
        except Exception:  # noqa: BLE001 - pausa em memória já vale
            pass
        self.note(
            "Leitura de comentários pausada por proteção do "
            f"computador: {reason}. As DMs continuam normais; "
            "retome na aba Comentários quando quiser.")

    def resume_comment_reading(self):
        """Botão dela: retoma comentários após pausa de proteção."""
        self._comment_resource_paused_until = 0.0
        self._comment_resource_pause_reason = ""
        self._comment_read_failures = 0
        self._comment_read_error = ""
        self._comment_read_next_retry_at = 0.0
        try:
            self.store.set_state("comments_resource_paused_until", "0")
            self.store.set_state("comments_resource_pause_reason", "")
        except Exception:  # noqa: BLE001
            pass
        self.note("Leitura de comentários retomada no painel")
        return self.request_comment_refresh(force=True)

    def request_comment_refresh(self, limit_posts=None, force=False):
        """Pede conferência leve no TikTok Studio, sem varrer vídeos.

        Abrir a aba nunca espera o TikTok. force=True é o botão
        dela (Atualizar/Retomar): fura espera e pausa de proteção.
        Sem force, pausa de proteção é respeitada.
        """
        if not self.robot_enabled():
            return self.comment_read_status()
        if not force and not self.heavy_reads_enabled():
            return self.comment_read_status()
        now = time.time()
        if force:
            self._comment_resource_paused_until = 0.0
            self._comment_resource_pause_reason = ""
            self._comment_read_next_retry_at = 0.0
        elif now < self._comment_resource_paused_until:
            return self.comment_read_status()
        thread = self._comment_read_thread
        if thread is not None and thread.is_alive():
            if force:
                self._comment_force_pending = True
            return self.comment_read_status()
        if not force and now < self._comment_read_next_retry_at:
            return self.comment_read_status()
        if not force and self._comment_read_last_ok_at \
                and now - self._comment_read_last_ok_at < 3600:
            return self.comment_read_status()
        self._comment_read_thread = threading.Thread(
            target=self._comment_refresh_worker,
            kwargs={"force": bool(force)},
            name="comentarios-leitura", daemon=True)
        self._comment_read_thread.start()
        return self.comment_read_status()

    def _comment_refresh_worker(self, force=False):
        while True:
            self.refresh_comments_now(
                include_notifications=True, force=force)
            if not self._comment_force_pending or self._stop.is_set():
                return
            self._comment_force_pending = False
            force = True
            self._comment_read_next_retry_at = 0.0

    def wait_comment_refresh(self, timeout=10):
        thread = self._comment_read_thread
        if thread is not None:
            thread.join(timeout)
        return self.comment_read_status()

    def poll_comments(self):
        if not self.heavy_reads_enabled():
            return self.comment_read_status()
        return self.refresh_comments_now(include_notifications=True)

    def _comment_read_failed(self, message):
        self._comment_read_failures += 1
        # Falha repetida espaça muito e, na terceira, pausa sozinho
        # por proteção. DM não entra nesta pausa.
        wait = min(300 * (2 ** min(self._comment_read_failures - 1, 3)),
                   3600)
        self._comment_read_error = message
        self._comment_read_next_retry_at = time.time() + wait
        if self._comment_read_failures >= 3:
            self._comment_resource_pause(
                "a leitura de comentários falhou várias vezes "
                "seguidas", seconds=max(
                    wait, self.COMMENT_RESOURCE_PAUSE_SECONDS))
        else:
            self.note(f"{message}; tento de novo sozinho em {wait}s")

    def refresh_comments_now(self, limit_posts=None,
                             include_notifications=True, force=False):
        """TikTok Studio primeiro; notificações só de reserva.

        Uma leitura pesada por vez no processo inteiro, no máximo
        20 comentários do Studio por rodada e uma página só.
        Nunca varre vídeos.
        """
        if not self._comment_read_lock.acquire(blocking=False):
            return self.comment_read_status()
        if not _HEAVY_SCAN_LOCK.acquire(blocking=False):
            self._comment_read_lock.release()
            status = self.comment_read_status()
            status["waiting_heavy_scan"] = True
            return status
        self._comment_reading = True
        started = time.time()
        period = self.caixinha_settings().get(
            "comment_auto_period_days")
        progress = {
            "started_at": started, "finished_at": None,
            "period_days": period,
            "phase": "olhando a página de comentários do TikTok Studio",
            "source": "tiktok_studio", "studio_found": 0,
            "comments_from_studio": 0, "studio_error": "",
            "videos_total": 0, "videos_done": 0, "videos_failed": 0,
            "videos_skipped_no_comments": 0, "comments_found": 0,
            "notifications_found": 0, "notifications_without_post": 0,
            "comments_from_notifications": 0,
            "video_errors": [],
        }
        self._comment_progress = progress
        self._save_comment_progress()
        try:
            if not self.robot_enabled():
                progress["phase"] = "robô desligado"
                progress["finished_at"] = time.time()
                self._save_comment_progress()
                return self.comment_read_status()
            if not force and time.time() < \
                    self._comment_resource_paused_until:
                progress["phase"] = "pausado por proteção do computador"
                progress["finished_at"] = time.time()
                self._save_comment_progress()
                return self.comment_read_status()
            # Backlog já suficiente: não acumular mais leitura até
            # ela responder/dispensar. Notificação nova continua
            # guardada no TikTok para a próxima conferência.
            try:
                backlog = len(self.store.comment_backlog(
                    limit=self.COMMENT_BACKLOG_PAUSE_AT + 1,
                    period_days=period))
            except Exception:  # noqa: BLE001
                backlog = 0
            if backlog >= self.COMMENT_BACKLOG_PAUSE_AT and not force:
                progress["phase"] = (
                    "pausado: já há comentários aguardando suficientes")
                progress["finished_at"] = time.time()
                self._comment_read_next_retry_at = time.time() + 1800
                self._save_comment_progress()
                return self.comment_read_status()
            self._comment_auto_round_left = self._comment_auto_round_limit
            self._ensure_comment_frontier()
            if not self.guard.allow_query():
                self._comment_read_error = (
                    "leitura de comentários pausada porque a sessão "
                    "precisa de atenção (entre de novo pelo QR se "
                    "pedir)")
                progress["phase"] = "sessão precisa de atenção"
                progress["finished_at"] = time.time()
                self._comment_read_next_retry_at = time.time() + 900
                self._save_comment_progress()
                return self.comment_read_status()
            now = time.monotonic()
            if now < self._scan_pause_until or now < self._scan_backoff_until:
                wait = max(self._scan_pause_until,
                           self._scan_backoff_until) - now
                self._comment_read_error = (
                    "leitura de comentários aguardando a vez para não "
                    "atrapalhar as DMs")
                self._comment_read_next_retry_at = time.time() + max(
                    60, wait)
                progress["phase"] = "aguardando a vez (DM primeiro)"
                progress["finished_at"] = time.time()
                self._save_comment_progress()
                return self.comment_read_status()
            if not self._wait_scan_turn("comentarios-studio"):
                progress["phase"] = "parado"
                progress["finished_at"] = time.time()
                self._save_comment_progress()
                return self.comment_read_status()
            studio_rows = []
            studio_error = None
            try:
                found = self.comment_actions.studio_comments(
                    limit=self.COMMENT_STUDIO_COUNT)
                if isinstance(found, list):
                    studio_rows = [row for row in found
                                   if isinstance(row, dict)
                                   ][:self.COMMENT_STUDIO_COUNT]
            except Exception as exc:  # noqa: BLE001 - reserva abaixo
                studio_error = exc
            if studio_error is not None and (
                    str(getattr(studio_error, "code", "") or "")
                    == "rate_limited"
                    or getattr(studio_error, "status", 0) == 429):
                self._scan_backoff_until = (
                    time.monotonic() + self._rate_limit_backoff)
                self.guard.log_outbound(
                    "rate_limit_backoff", process="ponte-poll",
                    espera_s=self._rate_limit_backoff)
                self._rate_limit_backoff = min(
                    self._rate_limit_backoff * 2,
                    RATE_LIMIT_BACKOFF_MAX_SECONDS)
                progress["phase"] = "TikTok pediu ritmo menor"
                progress["finished_at"] = time.time()
                self._save_comment_progress()
                self._comment_read_failed(
                    "o TikTok pediu ritmo menor nos comentários")
                return self.comment_read_status()
            if studio_error is not None and self._guard_logged_out(
                    studio_error, "ponte-poll", suspect=True):
                self._comment_read_error = (
                    "a sessão do robô caiu; leitura de "
                    "comentários parada até entrar de novo "
                    "pelo QR")
                progress["phase"] = "sessão caiu"
                progress["finished_at"] = time.time()
                self._save_comment_progress()
                return self.comment_read_status()
            progress["studio_found"] = len(studio_rows)
            if studio_rows:
                progress["source"] = "tiktok_studio"
                self._rate_limit_backoff = RATE_LIMIT_BACKOFF_START_SECONDS
                self.guard.mark_authenticated_read(process="ponte-poll")
                for row in studio_rows:
                    if self._stop.is_set() or self._sends_active > 0:
                        break
                    if self._register_comment_from_studio(row):
                        progress["comments_from_studio"] += 1
                        progress["comments_found"] += 1
            elif include_notifications:
                # Reserva: Studio vazio ou indisponível nesta versão.
                progress["phase"] = (
                    "TikTok Studio sem comentários; conferindo "
                    "notificações de reserva")
                progress["source"] = "notificacoes_reserva"
                if studio_error is not None:
                    progress["studio_error"] = self._friendly_error(
                        studio_error)
                try:
                    notices = self.comment_actions.notifications(
                        kind="comment",
                        count=self.COMMENT_NOTIFICATION_COUNT)
                except Exception as exc:  # noqa: BLE001
                    if str(getattr(exc, "code", "") or "") \
                            == "rate_limited" \
                            or getattr(exc, "status", 0) == 429:
                        self._scan_backoff_until = (
                            time.monotonic() + self._rate_limit_backoff)
                        self.guard.log_outbound(
                            "rate_limit_backoff", process="ponte-poll",
                            espera_s=self._rate_limit_backoff)
                        self._rate_limit_backoff = min(
                            self._rate_limit_backoff * 2,
                            RATE_LIMIT_BACKOFF_MAX_SECONDS)
                        progress["phase"] = "TikTok pediu ritmo menor"
                        progress["finished_at"] = time.time()
                        self._save_comment_progress()
                        self._comment_read_failed(
                            "o TikTok pediu ritmo menor nos comentários")
                        return self.comment_read_status()
                    if self._guard_logged_out(
                            exc, "ponte-poll", suspect=True):
                        self._comment_read_error = (
                            "a sessão do robô caiu; leitura de "
                            "comentários parada até entrar de novo "
                            "pelo QR")
                        progress["phase"] = "sessão caiu"
                        progress["finished_at"] = time.time()
                        self._save_comment_progress()
                        return self.comment_read_status()
                    progress["phase"] = "terminou com erro"
                    progress["finished_at"] = time.time()
                    self._save_comment_progress()
                    detail = self._friendly_error(exc)
                    if studio_error is not None:
                        detail = (
                            "TikTok Studio: "
                            f"{self._friendly_error(studio_error)}; "
                            f"notificações: {detail}")
                    self._comment_read_failed(
                        "não consegui ler os comentários: " + detail)
                    return self.comment_read_status()
                if not isinstance(notices, list):
                    notices = []
                notices = [n for n in notices
                           if isinstance(n, dict)
                           ][:self.COMMENT_NOTIFICATION_COUNT]
                self._rate_limit_backoff = RATE_LIMIT_BACKOFF_START_SECONDS
                self.guard.mark_authenticated_read(process="ponte-poll")
                progress["notifications_found"] = len(notices)
                for notice in notices:
                    if self._stop.is_set() or self._sends_active > 0:
                        break
                    post_id = self._comment_field(
                        notice, "post_id", "aweme_id", "video_id",
                        "item_id")
                    if not post_id:
                        progress["notifications_without_post"] += 1
                        continue
                    if self._register_comment_from_notice(notice):
                        progress["comments_from_notifications"] += 1
                        progress["comments_found"] += 1
            elif studio_error is not None:
                progress["phase"] = "terminou com erro"
                progress["finished_at"] = time.time()
                self._save_comment_progress()
                self._comment_read_failed(
                    "não consegui ler a página de comentários do "
                    "TikTok Studio: "
                    f"{self._friendly_error(studio_error)}")
                return self.comment_read_status()
            progress["finished_at"] = time.time()
            self._comment_read_last_ok_at = time.time()
            if not self._comments_bootstrapped:
                self._comments_bootstrapped = True
                self.store.set_state("comments_bootstrapped", "1")
            duration = time.time() - started
            if duration > self.COMMENT_SLOW_SCAN_SECONDS:
                progress["phase"] = "leitura concluída, mas demorou"
                self._save_comment_progress()
                self._comment_read_failed(
                    "a leitura de comentários demorou demais")
                return self.comment_read_status()
            progress["phase"] = "leitura concluída"
            self._save_comment_progress()
            self._comment_read_error = ""
            self._comment_read_failures = 0
            self._comment_read_next_retry_at = 0.0
            self.note(
                "Comentários conferidos no TikTok Studio"
                + (" (notificações de reserva)"
                   if progress.get("source") == "notificacoes_reserva"
                   else "")
                + f": {progress['studio_found']} no Studio, "
                f"{progress['notifications_found']} notificação(ões), "
                f"{progress['comments_found']} comentário(s) novos "
                "registrados; nenhum vídeo foi varrido")
            return self.comment_read_status()
            return self.comment_read_status()
        finally:
            self._comment_reading = False
            self._save_comment_progress()
            _HEAVY_SCAN_LOCK.release()
            self._comment_read_lock.release()

    def _register_comment_from_studio(self, row):
        """Registra comentário da página tiktokstudio/comment.

        Id real só quando a página devolve. Sem id real (ou sem
        vídeo), usa chave local claramente marcada para ela VER o
        aguardando; automática/manual não respondem sem prova.
        """
        if not isinstance(row, dict):
            return False
        text = self._comment_field(
            row, "text", "content", "comment_text").strip()
        author = self._comment_field(
            row, "author", "username", "unique_id").strip().lstrip("@")
        nickname = self._comment_field(
            row, "author_nickname", "nickname", "name").strip()
        if not text or not (author or nickname):
            return False
        post_id = self._comment_field(
            row, "post_id", "aweme_id", "video_id", "item_id")
        post_url = self._comment_field(
            row, "post_url", "video_url", "share_url")
        if not post_id and post_url:
            found = re.search(r"/(?:video|photo)/(\d+)", post_url)
            post_id = found.group(1) if found else ""
        comment_id = self._comment_field(row, "id", "comment_id", "cid")
        without_reply_id = not comment_id or not post_id
        if not comment_id:
            digest = hashlib.sha1(
                "|".join((author.lower(), nickname.lower(), text,
                          post_id, str(row.get("created") or "")))
                .encode("utf-8")).hexdigest()[:20]
            comment_id = f"studio-sem-id:{digest}"
        comment = {
            "id": comment_id, "text": text, "author": author,
            "author_nickname": nickname,
            "created": row.get("created") or row.get("create_time"),
            "avatar_url": self._comment_field(
                row, "avatar", "avatar_url", "author_avatar"),
            "comment_url": self._comment_field(
                row, "comment_url", "url", "share_url"),
            "_without_reply_id": without_reply_id,
            "_comment_source": "tiktok_studio",
        }
        before = self.store.get_comment_inbox(comment_id)
        record = self.handle_comment(
            comment, post_id, post_url or None,
            caption=self._comment_field(
                row, "caption", "description", "desc", "title"))
        return bool(record and before is None)

    def _register_comment_from_notice(self, notice):
        """Registra comentário descoberto só pela notificação.

        Notice real do TikSocket: id (notificação), users, text,
        created, post_id e, com o patch 0010, comment_id. Sem
        comment_id real, registra com id de notificação para ela
        VER o aguardando, mas a automática não responde (não há
        como responder sem o id do comentário) — fica visível.
        """
        if not isinstance(notice, dict):
            return False
        post_id = self._comment_field(
            notice, "post_id", "aweme_id", "video_id", "item_id")
        text = self._comment_field(notice, "text", "content").strip()
        users = notice.get("users") or []
        author = ""
        if isinstance(users, list) and users:
            author = str(users[0] or "").strip().lstrip("@")
        author = author or self._comment_field(
            notice, "author", "username", "unique_id").strip().lstrip("@")
        if not post_id or not text or not author:
            return False
        comment_id = self._comment_field(
            notice, "comment_id", "cid")
        from_notice_only = not comment_id
        if from_notice_only:
            notice_id = self._comment_field(notice, "id", "nid_str", "nid")
            if not notice_id:
                return False
            comment_id = f"notice:{notice_id}"
        created = notice.get("created") or notice.get("create_time")
        comment = {
            "id": comment_id, "text": text, "author": author,
            "created": created,
            "avatar_url": self._comment_field(
                notice, "avatar", "avatar_url", "author_avatar"),
            "comment_url": self._comment_field(
                notice, "comment_url", "url", "share_url"),
            "_from_notice_only": from_notice_only,
            "_without_reply_id": from_notice_only,
            "_comment_source": "notificacao",
        }
        before = self.store.get_comment_inbox(comment_id)
        record = self.handle_comment(comment, post_id, None)
        return bool(record and before is None)

    def _fetch_my_username(self):
        if not self.guard.allow_query():
            return None
        try:
            me = self.tiktok.me()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-me")
            self.note(f"Não consegui descobrir o usuário do TikTok: {exc}")
            return None
        if isinstance(me, dict) and me:
            self.guard.mark_authenticated_read(process="ponte-me")
        profile = me.get("profile") if isinstance(me, dict) else None
        username = profile.get("username") if isinstance(profile, dict) else None
        if username:
            self._my_username = username
        return username

    def _deliver_post_comments(self, post_id, post_url, seen_posts,
                               caption=""):
        # Não varrer vídeos (correção dela, 2026-12-31). Comentário
        # pela página do TikTok Studio; notificação só de reserva.
        return False

    def _is_blocked(self, text):
        lowered = text.lower()
        return any(word in lowered for word in self._block_words)

    @staticmethod
    def _normalize_for_keyword(text):
        decomposed = unicodedata.normalize("NFKD", str(text or "").lower())
        return "".join(
            ch for ch in decomposed if not unicodedata.combining(ch))

    @classmethod
    def _comment_keyword_match(cls, text, keywords):
        """Compat: palavra/frase inteira contida, sem maiúscula/acento."""
        from .triggers import match_trigger
        return match_trigger(text, "contem", keywords)

    def _comment_auto_plan(self, comment, post_id, force=False,
                           allow_retry=False):
        """Plano da automática de comentário, ou None.

        Automática ligada, ou force=True no botão do backlog dela.
        A resposta vai DIRETO no TikTok e ATTO é filtro separado. Sem plano (sem gatilho, ignorado, palavra de saída,
        já respondido), o comentário fica registrado na aba — ATTO é filtro separado.
        """
        settings = self.caixinha_settings()
        if not (settings["comment_auto_enabled"]
                or settings.get("comment_macro_enabled")) and not force:
            return None
        comment_id = self._comment_field(comment, "id", "comment_id", "cid")
        text = self._comment_field(comment, "text", "content", "comment").strip()
        username = self._comment_field(
            comment, "author", "username", "unique_id").strip().lstrip("@")
        if not comment_id or not post_id or not text:
            return None
        from .triggers import is_ignored, match_trigger
        if is_ignored((comment_id, username, post_id),
                      settings.get("auto_ignore_list")):
            return None
        own = bool(comment.get("from_me") or comment.get("is_self")
                   or comment.get("self")
                   or (username and self._my_username
                       and username.lower()
                       == str(self._my_username).lower()))
        if own:
            if not settings.get("auto_listening_from_me"):
                return None
            if self._auto_finish_match(text, settings):
                self.store.set_state(
                    f"comment_auto_closed:{username.lower() or comment_id}",
                    str(time.time()))
                return None
            if settings.get("auto_stop_bot_from_me", True):
                return None
        elif self._auto_finish_match(text, settings):
            self.store.set_state(
                f"comment_auto_closed:{username.lower() or comment_id}",
                str(time.time()))
            self.note(
                f"Robô pausado nos comentários para @{username} "
                "(palavra de saída)")
            return None
        expire = float(settings.get("auto_expire_minutes") or 0) * 60
        closed = self.store.get_state(
            f"comment_auto_closed:{username.lower() or comment_id}")
        if closed:
            try:
                still = expire <= 0 or time.time() - float(closed) <= expire
            except (TypeError, ValueError):
                still = True
            if still:
                return None
        keyword = match_trigger(
            text, settings.get("comment_trigger_type"),
            settings.get("comment_auto_keywords"),
            settings.get("comment_trigger_regex"))
        kind = "automatica"
        versions = settings["comment_auto_texts"]
        if not keyword:
            if (settings.get("comment_trigger_type") == "todas"
                    or not settings.get("auto_unknown_texts")):
                return None
            kind = "desconhecida"
            keyword = "não entendi"
            versions = settings["auto_unknown_texts"]
        claim_key = f"comment_auto_replied:{comment_id}"
        person_key = (
            f"comment_auto_person:{str(post_id)}:"
            f"{username.lower() or comment_id}")
        if self.store.get_state(claim_key) and not allow_retry:
            return None
        person_at = self.store.get_state(person_key)
        if person_at and not allow_retry:
            try:
                fresh = expire <= 0 or time.time() - float(person_at) <= expire
            except (TypeError, ValueError):
                fresh = True
            if fresh:
                return None
        nickname = self._comment_field(
            comment, "author_nickname", "nickname", "name").strip()
        def _render(version_list, max_chars, mark):
            out = []
            for version in version_list:
                candidate = (
                    version.replace(
                        "{usuario}", f"@{username}" if username else "")
                    .replace("{nome}", nickname or username).strip())
                if mark and username and f"@{username}" not in candidate:
                    marked = f"@{username} {candidate}"
                    if len(marked) <= max_chars:
                        candidate = marked
                if candidate and len(candidate) <= max_chars:
                    out.append(candidate)
            return out
        # Modo DM só para quem pediu (gatilho casou) e com @ certo:
        # "não entendi" e comentário próprio nunca viram DM frio.
        mode = settings.get("comment_auto_mode") or "comentario"
        if settings.get("comment_macro_enabled") and not force:
            mode = "macro"
        if kind != "automatica" or own:
            mode = "comentario"
        rendered = _render(versions, COMMENT_MAX_CHARS, mark=True)
        dm_rendered = _render(
            settings.get("comment_dm_texts") or [], 1000, mark=False)
        notice_rendered = _render(
            settings.get("comment_dm_notice_texts") or [],
            COMMENT_MAX_CHARS, mark=True)
        if mode == "dm" and (not dm_rendered or not notice_rendered):
            self.note(
                "Automática comentário->DM NÃO enviada: falta texto "
                "do DM ou do aviso que caiba no limite")
            return None
        if mode == "macro":
            if settings.get("comment_macro_reply") and not rendered:
                self.note("Macro NÃO enviada: falta resposta que caiba")
                return None
            if settings.get("comment_macro_dm") and not dm_rendered:
                self.note("Macro NÃO enviada: falta texto do DM")
                return None
            if settings.get("comment_macro_dm") and not username:
                self.note("Macro NÃO enviada: comentário sem @ certo")
                return None
        if mode == "comentario" and not rendered:
            self.note(
                "Automática de comentário NÃO enviada: nenhuma versão "
                f"cabe em {COMMENT_MAX_CHARS} caracteres marcando a pessoa")
            return None
        return {
            "comment_id": comment_id, "post_id": post_id,
            "username": username, "keyword": keyword, "kind": kind,
            "mode": mode,
            "reply": random.choice(rendered) if rendered else "",
            "dm_text": random.choice(dm_rendered) if dm_rendered else "",
            "notice": (random.choice(notice_rendered)
                       if notice_rendered else ""),
            "claim_key": claim_key, "person_key": person_key,
            "settings": settings,
        }

    @staticmethod
    def _result_id(result, *keys):
        """ID de uma resposta do TikSocket, em qualquer embrulho."""
        if not isinstance(result, dict):
            return ""
        for key in keys:
            value = result.get(key)
            if value not in (None, ""):
                return str(value)
        for nest in ("comment", "message", "result", "item", "data"):
            inner = result.get(nest)
            if isinstance(inner, dict):
                found = BridgeService._result_id(inner, *keys)
                if found:
                    return found
        return ""

    def _like_comment_best_effort(self, plan, comment_id, what):
        """Curte sem travar o fluxo: falha vira evento visível."""
        if not comment_id:
            self.note(
                f"Não curti {what}: o TikTok não devolveu o ID "
                "desse comentário")
            return False
        try:
            self.comment_actions.like_comment(plan["post_id"], comment_id)
            self.store.set_state(
                f"comment_liked:{comment_id}", str(time.time()))
            if self.store.get_comment_inbox(comment_id):
                self.store.mark_comment_liked(comment_id, "automatica")
            self.note(f"Curti {what} (comentário {comment_id})")
            return True
        except Exception as exc:  # noqa: BLE001 - não trava DM/aviso
            self.note(
                f"Não consegui curtir {what} "
                f"(comentário {comment_id}): "
                f"{self._friendly_error(exc)}")
            self._guard_logged_out(exc, "ponte-comentario-curtida")
            return False

    def _send_comment_auto(self, plan):
        settings = plan["settings"]
        # Reserva antes de enviar: poll repetido/reinício não duplica.
        self.store.set_state(plan["claim_key"], str(time.time()))
        self.store.set_state(plan["person_key"], str(time.time()))
        wait = float(settings.get("auto_debounce_seconds") or 0) + min(
            float(settings.get("auto_typing_delay_ms") or 0), 10000) / 1000.0
        def _close_if_needed():
            if not settings.get("auto_keep_open", True):
                self.store.set_state(
                    "comment_auto_closed:"
                    f"{plan['username'].lower() or plan['comment_id']}",
                    str(time.time()))
        def _reply_and_like(text, what):
            result = self.comment_actions.reply_comment(
                plan["post_id"], plan["comment_id"], text)
            self.counters["enviada"] += 1
            self.last_send_at = self._now()
            if settings.get("comment_like_enabled", True):
                own_id = self._result_id(
                    result, "id", "comment_id", "cid")
                self._like_comment_best_effort(
                    plan, own_id, "minha própria resposta")
            return result
        def _mark(state, reason="", error=""):
            if self.store.get_comment_inbox(plan["comment_id"]):
                self.store.set_comment_state(
                    plan["comment_id"], state, reason=reason,
                    error=error,
                    replied_at=time.time() if state == "respondido" else None)
        def _do_send():
            self._send_begin()
            try:
                if plan.get("mode") == "macro":
                    # Fluxo dela: palavra-chave -> tenta chamar no
                    # DM pedindo WhatsApp; perfil bloqueado/DM não
                    # aceito -> responde no comentário mesmo pedindo
                    # WhatsApp (plano B, uma vez). Nos dois casos
                    # curte. Só diz que enviou DM com confirmação
                    # (call_dm exige prova); falha vira plano B.
                    steps = {}
                    if settings.get("comment_macro_like"):
                        steps["curtir"] = self._like_comment_best_effort(
                            plan, plan["comment_id"],
                            f"o comentário de @{plan['username']}")
                    dm_ok = None
                    if settings.get("comment_macro_dm"):
                        result = self.call_dm_from_comment(
                            comment_id=plan["comment_id"],
                            author=plan["username"],
                            text=plan["dm_text"], source="macro")
                        dm_ok = bool(result.get("ok"))
                        steps["dm"] = dm_ok
                        if not dm_ok:
                            self.note(
                                "Macro: DM não entrou (perfil "
                                "bloqueado ou não aceitou): "
                                + str(result.get("error") or "erro")
                                + " — plano B no comentário")
                    if settings.get("comment_macro_reply") and (
                            dm_ok is None or not dm_ok):
                        try:
                            self.comment_actions.reply_comment(
                                plan["post_id"], plan["comment_id"],
                                plan["reply"])
                            self.counters["enviada"] += 1
                            steps["responder"] = True
                            _mark("respondido",
                                  "respondido pela macro (plano B)"
                                  if dm_ok is False else
                                  "respondido pela macro")
                        except Exception as exc:  # noqa: BLE001
                            steps["responder"] = False
                            self.note(
                                "Macro: responder no comentário "
                                "falhou: "
                                + self._friendly_error(exc))
                    elif settings.get("comment_macro_reply") and dm_ok:
                        steps["responder"] = True
                        _mark("respondido", "macro chamou no DM")
                    self.last_send_at = self._now()
                    _close_if_needed()
                    self.note(
                        "Macro do comentário: "
                        + ", ".join(
                            f"{name}={'ok' if done else 'falhou'}"
                            for name, done in steps.items()))
                    pause = float(settings.get(
                        "comment_macro_pause_seconds") or 0)
                    if pause:
                        time.sleep(min(pause, 3600))
                    return bool(steps) and all(steps.values())
                if plan.get("mode") != "dm":
                    self.comment_actions.reply_comment(
                        plan["post_id"], plan["comment_id"], plan["reply"])
                    self.counters["enviada"] += 1
                    self.last_send_at = self._now()
                    _close_if_needed()
                    self.note(
                        "Automática de comentário enviada direto no TikTok "
                        f"(gatilho '{plan['keyword']}', comentário "
                        f"{plan['comment_id']}, resposta direta no TikTok)")
                    _mark("respondido", "respondido automático")
                    return True
                # Fluxo comentário -> DM. Ordem obrigatória:
                # curtir a pessoa (sem travar) -> DM pelo @ ->
                # só com DM confirmado, aviso no comentário ->
                # curtir a própria resposta. ATTO só conforme o filtro dela.
                if settings.get("comment_like_enabled", True):
                    self._like_comment_best_effort(
                        plan, plan["comment_id"],
                        f"o comentário de @{plan['username']}")
                dm_error = None
                if not plan["username"]:
                    dm_error = ValueError(
                        "comentário sem @ da pessoa; sem certeza do "
                        "destinatário, o DM não foi enviado")
                else:
                    try:
                        # client_id estável por comentário: retry/
                        # reinício nunca manda o DM duas vezes.
                        result = self.comment_actions.start_chat(
                            plan["username"], plan["dm_text"],
                            client_id=(
                                f"comment-dm-{plan['comment_id']}")[:64])
                        # Sem erro = bolha conferida pelo TikSocket
                        # (pending = bolha apareceu, confirmação do
                        # servidor pendente, igual ao envio atual).
                        # Resposta vazia/sem ID é incerta: não dizer
                        # "te enviei" sem prova.
                        proof = self._result_id(
                            result, "id", "message_id", "chat_id",
                            "conversation_id")
                        pending = bool(
                            isinstance(result, dict)
                            and (result.get("pending")
                                 or (isinstance(result.get("message"), dict)
                                     and result["message"].get("pending"))))
                        if not proof and not pending:
                            raise ValueError(
                                "o TikTok não confirmou o DM "
                                "(sem ID da mensagem/conversa)")
                        self.counters["enviada"] += 1
                        self.last_send_at = self._now()
                        self.note(
                            "DM enviado para quem comentou "
                            f"(@{plan['username']}, gatilho "
                            f"'{plan['keyword']}', comentário "
                            f"{plan['comment_id']}"
                            + (", bolha apareceu; confirmação do "
                               "servidor pendente" if pending else "")
                            + "; resposta direta no TikTok)")
                    except Exception as exc:  # noqa: BLE001
                        dm_error = exc
                if dm_error is not None:
                    self.counters["erro"] += 1
                    self.last_error = str(dm_error)
                    self.note(
                        "DM para quem comentou NÃO enviado "
                        f"(@{plan['username'] or '?'}, comentário "
                        f"{plan['comment_id']}): "
                        f"{self._friendly_error(dm_error)} — aviso "
                        "'te enviei no DM' NÃO foi postado")
                    self._guard_logged_out(
                        dm_error, "ponte-comentario-dm")
                    if settings.get("comment_dm_fallback") == \
                            "comentario_whatsapp" and plan["reply"]:
                        try:
                            _reply_and_like(
                                plan["reply"],
                                "plano B no comentário")
                            _close_if_needed()
                            self.note(
                                "Plano B enviado no comentário "
                                "chamando para o WhatsApp "
                                f"(comentário {plan['comment_id']})")
                            _mark("respondido",
                                  "plano B no comentário")
                            return True
                        except Exception as exc:  # noqa: BLE001
                            self.counters["erro"] += 1
                            self.last_error = str(exc)
                            self.note(
                                "Plano B no comentário também NÃO "
                                f"enviado (comentário "
                                f"{plan['comment_id']}): "
                                f"{self._friendly_error(exc)}")
                            self._guard_logged_out(
                                exc, "ponte-comentario-auto")
                    _mark("falha", "falha ao responder",
                          self._friendly_error(dm_error))
                    return False
                # DM confirmado: agora sim o aviso no comentário.
                try:
                    _reply_and_like(plan["notice"], "aviso no comentário")
                except Exception as exc:  # noqa: BLE001
                    self.counters["erro"] += 1
                    self.last_error = str(exc)
                    self.note(
                        "DM enviado, mas o aviso no comentário NÃO "
                        f"saiu (comentário {plan['comment_id']}): "
                        f"{self._friendly_error(exc)} — não vou "
                        "reenviar o DM para não duplicar")
                    self._guard_logged_out(exc, "ponte-comentario-auto")
                    _mark("falha", "DM enviado, aviso falhou",
                          self._friendly_error(exc))
                    return False
                _close_if_needed()
                _mark("respondido", "DM + aviso no comentário")
                self.note(
                    "Aviso 'te enviei no DM' postado no comentário "
                    f"{plan['comment_id']} (resposta direta no TikTok)")
                return True
            except Exception as exc:  # noqa: BLE001 - falha visível, sem retry
                self.counters["erro"] += 1
                self.last_error = str(exc)
                self.note(
                    "Automática de comentário NÃO enviada "
                    f"(gatilho '{plan['keyword']}', comentário "
                    f"{plan['comment_id']}): {self._friendly_error(exc)}")
                self._guard_logged_out(exc, "ponte-comentario-auto")
                _mark("falha", "falha ao responder",
                      self._friendly_error(exc))
                return False
            finally:
                self._send_end()
        if wait > 0:
            timer = threading.Timer(wait, _do_send)
            timer.daemon = True
            timer.start()
            return True
        return bool(_do_send())

    def _maybe_comment_auto_reply(self, comment, post_id):
        plan = self._comment_auto_plan(comment, post_id)
        return bool(plan and self._send_comment_auto(plan))

    def handle_comment(self, comment, post_id, post_url, caption=""):
        """Registra comentário na aba e responde só quando deve.

        Leitura sempre viva: automática desligada registra e mostra,
        sem responder. Backlog recente sem resposta nossa fica
        aguardando; só responde no período escolhido ao ligar ou no
        botão dela. Antigo demais (>30 dias) é antigo ignorado.
        No ATTO só conforme o filtro dela, em conversa separada.
        """
        if not isinstance(comment, dict):
            return None
        comment_id = self._comment_field(comment, "id", "comment_id", "cid")
        text = self._comment_field(
            comment, "text", "content", "comment").strip()
        if not comment_id or not text:
            return None
        username = self._comment_field(
            comment, "author", "username", "unique_id").strip().lstrip("@")
        nickname = self._comment_field(
            comment, "author_nickname", "nickname", "name")
        stamp = self._comment_stamp(comment)
        now = time.time()
        frontier = self._ensure_comment_frontier()
        settings = self.caixinha_settings()
        period = settings.get("comment_auto_period_days")
        keyword = self._comment_trigger(text, settings)
        own = bool(comment.get("from_me") or comment.get("is_self")
                   or comment.get("self")
                   or (username and self._my_username
                       and username.lower()
                       == str(self._my_username).lower()))
        existing = self.store.get_comment_inbox(comment_id)
        after_frontier = bool(
            (stamp is not None and stamp > frontier)
            or (stamp is None and self._comments_bootstrapped
                and existing is None))
        # Estado inicial/classificação.
        state, reason = "novo", ""
        if own:
            state, reason = "ignorado", "comentário da própria conta"
        elif self._comment_has_own_reply(comment) or self.store.get_state(
                f"comment_auto_replied:{comment_id}"):
            state, reason = "respondido", "já tem resposta nossa"
        elif self._is_blocked(text):
            state, reason = "ignorado", "palavra bloqueada"
        else:
            from .triggers import is_ignored
            if is_ignored((comment_id, username, post_id),
                          settings.get("auto_ignore_list")):
                state, reason = "ignorado", "na lista de ignorados"
            elif self._auto_finish_match(text, settings):
                state, reason = "ignorado", "palavra de saída"
                self.store.set_state(
                    f"comment_auto_closed:{username.lower() or comment_id}",
                    str(now))
            elif stamp is not None and stamp < now - \
                    self.COMMENT_BACKLOG_MAX_DAYS * 86400:
                state, reason = "antigo", "antigo demais (mais de 30 dias)"
            elif not keyword:
                state, reason = "sem_gatilho", "sem palavra-chave"
            elif not after_frontier:
                state, reason = (
                    "aguardando",
                    "backlog sem resposta nossa, aguardando sua escolha")
            else:
                state, reason = "aguardando", "novo, aguardando resposta"
        if not str(comment_id).startswith(
                ("notice:", "studio-sem-id:")):
            # O mesmo comentário pode ter sido visto antes sem id
            # real. Ao chegar com id, a cópia sem id sai do caminho
            # para não duplicar aguardando nem responder duas vezes.
            for old in self.store.comment_inbox_list(
                    "todos", limit=1000):
                if old["comment_id"] == comment_id or not str(
                        old["comment_id"]).startswith(
                            ("notice:", "studio-sem-id:")):
                    continue
                if (old.get("author") or "").lower() == username.lower() \
                        and (old.get("text") or "").strip() == text \
                        and (not old.get("post_id")
                             or not post_id
                             or str(old["post_id"]) == str(post_id)):
                    old_display = self.store.get_comment_conversation(
                        old["comment_id"])
                    if old_display and not self.store.get_comment_conversation(comment_id):
                        # Já estava no ATTO sem id: reaproveita a
                        # mesma conversa, sem duplicar no ATTO.
                        self.store.save_comment_conversation(
                            comment_id, old_display, str(post_id or ""))
                        self.store.claim_delivered(
                            "comment_atto",
                            [f"comment-atto:{comment_id}"],
                            [f"comment-atto:{comment_id}"])
                    self.store.set_comment_state(
                        old["comment_id"], "ignorado",
                        reason="mesmo comentário já registrado com "
                               "o id real")
        record, created = self.store.upsert_comment_inbox({
            "comment_id": comment_id, "post_id": str(post_id or ""),
            "post_url": post_url or "", "caption": caption or "",
            "author": username, "nickname": nickname,
            "avatar_url": self._comment_field(
                comment, "avatar", "avatar_url", "author_avatar"),
            "comment_url": self._comment_field(
                comment, "comment_url", "url", "share_url"),
            # Só estado explícito da fonte; sem campo = desconhecido.
            "liked": self._comment_liked_value(comment),
            "liked_source": (
                "tiktok" if self._comment_liked_value(comment)
                is not None else ""),
            "text": text,
            "comment_at": stamp,
            "first_seen_at": (existing or {}).get("first_seen_at") or now,
            "last_seen_at": now, "state": state,
            "has_trigger": bool(keyword), "keyword": keyword or "",
            "reason": reason, "error": "",
            "replied_at": now if state == "respondido" else None,
            "after_frontier": after_frontier})
        if created:
            self.counters["comentario_recebido"] += 1
            self.last_comment_at = self._now()
        self.store.mark_delivered("comment", comment_id, None)
        if record["state"] in ("respondido", "antigo", "ignorado"):
            return record
        # ATTO antes da automática: filtro "aguardando" pega o
        # comentário como chegou, mesmo se a automática responder
        # logo depois. Sem id real também aparece para ela ver;
        # responder por lá falha visível, nunca vira DM.
        self._maybe_deliver_comment_to_atto(
            record, comment=comment, settings=settings)
        record = self.store.get_comment_inbox(comment_id) or record
        # Elegível para automática agora?
        if comment.get("_without_reply_id") or \
                comment.get("_from_notice_only"):
            # Sem id real/vídeo não dá para responder: fica
            # aguardando visível, sem fingir resposta.
            if record["state"] == "aguardando":
                source = (
                    "página de comentários do TikTok Studio"
                    if comment.get("_comment_source") == "tiktok_studio"
                    else "notificação")
                self.store.set_comment_state(
                    comment_id, "aguardando",
                    reason=f"descoberto pela {source}; sem o id real "
                           "do comentário/vídeo para responder sozinho")
                return self.store.get_comment_inbox(comment_id)
            return record
        auto_on = bool(settings.get("comment_auto_enabled")
                       or settings.get("comment_macro_enabled"))
        if settings.get("comment_macro_enabled"):
            self._comment_auto_round_limit = max(1, min(20, int(
                settings.get("comment_macro_limit") or 5)))
        is_backlog = not record.get("after_frontier")
        catch_up = bool(
            auto_on and period and float(period) > 0
            and self._comment_within_period(record, period, now=now))
        fresh = bool(auto_on and record.get("after_frontier")
                     and created)
        # Comentário já aguardando de leitura anterior só entra no
        # catch-up do período escolhido; ligar depois sem período
        # (só daqui para frente) não responde backlog sozinho.
        if not (fresh or catch_up):
            return record
        if self._comment_auto_round_left <= 0:
            if record["state"] not in ("aguardando", "falha"):
                self.store.set_comment_state(
                    comment_id, "aguardando",
                    reason="aguardando próxima rodada (limite por rodada)")
            return self.store.get_comment_inbox(comment_id)
        plan = self._comment_auto_plan(comment, post_id)
        if not plan:
            # Sem plano: pessoa já respondida neste vídeo sai do
            # aguardando; resto fica como classificado.
            person_key = (
                f"comment_auto_person:{str(post_id)}:"
                f"{username.lower() or comment_id}")
            if keyword and self.store.get_state(person_key):
                self.store.set_comment_state(
                    comment_id, "ignorado",
                    reason="pessoa já respondida neste vídeo")
            return self.store.get_comment_inbox(comment_id)
        self._comment_auto_round_left -= 1
        self._send_comment_auto(plan)
        return self.store.get_comment_inbox(comment_id)

    # -- resposta saindo (webhook do Chatwoot) -----------------------------


    @staticmethod
    def _is_imported_history(payload):
        attrs={}
        for key in ("additional_attributes","content_attributes"):
            if isinstance(payload.get(key),dict): attrs.update(payload[key])
        markers=("tiktok_history","history_import","imported_history","external_echo","historico_importado")
        if any(attrs.get(k) not in (None,False,"",0,"0","false") for k in markers): return True
        source=str(payload.get("source_id") or "").lower()
        if source.startswith(("tiktok-history","tiktok-import","history-","import-")): return True
        created=payload.get("created_at")
        try:
            if isinstance(created,(int,float)): ts=float(created)
            elif isinstance(created,str) and created.strip().isdigit(): ts=float(created)
            elif isinstance(created,str): ts=datetime.fromisoformat(created.replace("Z","+00:00")).timestamp()
            else: return False
            return time.time()-ts>900
        except Exception:
            return False

    def handle_outbound(self, payload):
        """Recebe o payload do webhook message_created do Chatwoot.

        Só reage a mensagem de saída, não privada, de conversa TikTok.
        """
        if not isinstance(payload, dict):
            return
        if payload.get("event") != "message_created":
            return
        if payload.get("message_type") != "outgoing":
            return
        if payload.get("private"):
            return
        if self._is_imported_history(payload):
            self.guard.log_outbound("historico_importado_ignorado", message_id=payload.get("id"))
            self.note("Histórico importado ignorado: não tento enviar de novo no TikTok")
            return
        conversation = payload.get("conversation") or {}
        attrs = conversation.get("custom_attributes") or {}
        tipo = attrs.get("tiktok_tipo")
        if attrs.get("tiktok_kind") == "comment":
            tipo = "comentario"
        elif attrs.get("tiktok_kind") == "dm":
            tipo = "dm"
        if tipo not in ("dm", "comentario"):
            return
        content = (payload.get("content") or "").strip()
        message_id = payload.get("id")
        display_id = conversation.get("id")
        if message_id is not None:
            with self._outbound_lock:
                if message_id in self._outbound_seen:
                    self.guard.log_outbound("webhook_duplicado_ignorado", message_id=message_id)
                    return
                self._outbound_seen.add(message_id)
                if len(self._outbound_seen) > 1000:
                    self._outbound_seen = set(
                        list(self._outbound_seen)[-500:])
        # Anti-replay persistente: mesmo webhook depois de reiniciar a
        # ponte não reenvia a mesma bolha (era só memória). Só reserva
        # quando vai enviar de verdade, abaixo.
        self.guard.log_outbound(
            "webhook_recebido", tipo=tipo, message_id=message_id,
            display_id=display_id, chars=len(content),
        )
        if not self.guard.allow_query():
            self._notify_agent(
                display_id,
                "Não consegui enviar no TikTok: o robô está desconectado "
                "(sessão caiu) e as consultas estão paradas até a retomada "
                "manual na página de status.",
            )
            return
        if not self.store.claim_outbound_webhook(message_id):
            self.guard.log_outbound(
                "webhook_duplicado_ignorado", message_id=message_id)
            return
        if tipo == "dm":
            if content and attrs.get("tiktok_chat_id"):
                self._human_replied(str(attrs["tiktok_chat_id"]), content)
            self._send_dm(display_id, attrs.get("tiktok_chat_id"), content, payload, message_id)
        else:
            post_id = attrs.get("tiktok_post_id")
            comment_id = attrs.get("tiktok_comment_id")
            stored = self.store.get_comment_by_display(display_id) \
                if display_id else None
            if stored:
                # Conversa criada sem id e depois casada com o id
                # real: o banquinho tem o identificador certo.
                if stored.get("comment_id") and not str(
                        stored["comment_id"]).startswith(
                            ("notice:", "studio-sem-id:")):
                    comment_id = stored["comment_id"]
                post_id = post_id or stored.get("post_id")
            self._reply_comment(
                display_id, post_id, comment_id, content, message_id)

    def _send_dm(self, display_id, chat_id, content, payload, message_id):
        if not self.robot_enabled():
            self.counters["erro"] += 1
            self.last_error = "robô desligado no painel"
            self.note("Resposta NÃO enviada: robô desligado no painel")
            self._notify_agent(
                display_id,
                "Não consegui enviar no TikTok: o robô está desligado "
                "no painel. Toque em Ligar robô e tente de novo "
                "(a sessão continua guardada).",
            )
            return
        if not chat_id:
            self.counters["erro"] += 1
            self.last_error = "conversa sem identificador do TikTok"
            self.guard.log_outbound("envio_falhou", motivo="sem_identificador", message_id=message_id)
            self.note("Resposta NÃO enviada: conversa sem identificador do TikTok")
            self._notify_agent(
                display_id,
                "Não consegui enviar no TikTok: esta conversa não tem o "
                "identificador da pessoa guardado, então não envio no escuro.",
            )
            return
        attachments = payload.get("attachments") or []
        if not content and attachments:
            self._notify_agent(
                display_id,
                "O anexo não foi enviado: a DM do TikTok só aceita texto. "
                "Escreva a mensagem em texto para enviar.",
            )
            return
        if not content:
            return
        client_id = f"chatwoot-{message_id}"
        self._send_begin()
        try:
            self._send_dm_attempts(display_id, chat_id, content, message_id, client_id)
        finally:
            self._send_end()

    def _resolve_chat_id(self, display_id, chat_id):
        """404 no envio: acha o chat_id atual da mesma conversa.

        Primeiro o mapa guardado da conversa do Chatwoot; depois a
        lista de conversas do TikTok casando o segmento da pessoa
        (chat_id é 0:1:<eu>:<pessoa> ou parecido). Sem certeza, None:
        nunca envia para outra pessoa no escuro.
        """
        try:
            stored = self.store.get_chat_by_display(display_id) if display_id else None
        except Exception:  # noqa: BLE001
            stored = None
        if stored and str(stored) != str(chat_id):
            return str(stored)
        parts = [x for x in str(chat_id or "").split(":") if x]
        peer = parts[-1] if len(parts) >= 3 else ""
        if not peer:
            return None
        try:
            chats = self.tiktok.chats()
        except Exception:  # noqa: BLE001
            return None
        matches = []
        for chat in chats or []:
            if not isinstance(chat, dict) or not chat.get("id"):
                continue
            cid = str(chat["id"])
            if cid == str(chat_id):
                continue
            cparts = [x for x in cid.split(":") if x]
            if peer in cparts or str(chat.get("peer_id") or "") == peer:
                matches.append(cid)
        return matches[0] if len(matches) == 1 else None

    # -- confirmação de entrega (eco da bolha) ---------------------------

    @staticmethod
    def _norm_text(text):
        return " ".join(str(text or "").split()).lower()

    def _register_echo(self, client_id, chat_id, content, display_id, message_id):
        with self._echo_lock:
            now = time.monotonic()
            self._echo_pending = {
                k: v for k, v in self._echo_pending.items()
                if v["expires"] > now or v["confirmed"]}
            entry = self._echo_pending.get(client_id)
            if entry is None:
                entry = {
                    "chat_id": str(chat_id or ""), "text": self._norm_text(content),
                    "client_id": str(client_id or ""),
                    "display_id": display_id, "message_id": message_id,
                    "event": threading.Event(), "confirmed": False,
                    "patched": False, "expires": now + self._echo_ttl,
                }
                self._echo_pending[client_id] = entry
            return entry

    def _patch_delivery(self, entry, status, external_source_id=None, error=None):
        display_id, message_id = entry.get("display_id"), entry.get("message_id")
        if not display_id or not isinstance(message_id, int):
            return False
        # Lock próprio: eco (outra thread) e retorno do envio não podem
        # ver "patched" antes do PATCH realmente sair.
        with self._patch_lock:
            with self._echo_lock:
                if entry.get("patched_status") == status:
                    return True
                if entry.get("patched_status") == "delivered":
                    return True
                entry["patched"] = True
                entry["patched_status"] = status
            try:
                source_id = self.store.get_source_by_display(display_id)
                if not source_id:
                    with self._echo_lock:
                        entry["patched"] = False
                        entry["patched_status"] = ""
                    return False
                self.chatwoot.update_message_status(
                    source_id, display_id, message_id, status,
                    external_source_id=external_source_id, external_error=error)
                if status == "delivered":
                    # Entregue aguarda visto no banquinho (fase 1):
                    # atravessa reinício, expira em ~7 dias, e só
                    # vira read quando a pessoa responder. Falha ao
                    # guardar não desfaz a entrega já confirmada.
                    try:
                        self.store.save_outbound_read_pending(
                            entry.get("chat_id"), display_id, message_id,
                            source_id=source_id,
                            tiktok_id=external_source_id or "",
                            client_id=entry.get("client_id") or "")
                    except Exception as exc:  # noqa: BLE001
                        self.note(
                            "Entrega confirmada, mas não consegui guardar "
                            f"o aguardando-visto: {exc}")
                elif status == "failed":
                    try:
                        self.store.discard_outbound_read_pending(
                            display_id, message_id)
                    except Exception:  # noqa: BLE001
                        pass
                return True
            except Exception as exc:  # noqa: BLE001 - log visível
                with self._echo_lock:
                    entry["patched"] = False
                    entry["patched_status"] = ""
                self.note(f"Não consegui confirmar a entrega no ATTO: {exc}")
                return False

    def _patch_seen_pending(self, chat_id, pending, motivo, evento):
        """PATCH read uma vez em cada saída aguardando da lista.

        Registrado no banquinho para nunca repetir; falha fica
        visível e a saída continua aguardando para a próxima prova
        (resposta ou indicador), sem loop nem rajada.
        """
        marked = 0
        with self._read_patch_lock:
            for item in pending:
                source_id = (item.get("source_id")
                             or self.store.get_source_by_display(
                                 item["display_id"]))
                if not source_id:
                    self.note(
                        "Visto aguardando sem source_id da conversa "
                        f"{item['display_id']}; não marquei read")
                    continue
                try:
                    self.chatwoot.update_message_status(
                        source_id, item["display_id"], item["message_id"],
                        "read",
                        external_source_id=item.get("tiktok_id") or None)
                except Exception as exc:  # noqa: BLE001 - visível, sem rajada
                    # Continua aguardando: próxima resposta dela tenta
                    # de novo uma vez, sem loop nem travar recebimento.
                    self.guard.log_outbound(
                        "visto_patch_falhou", message_id=item["message_id"],
                        chat_tail=str(chat_id)[-4:])
                    self.note(
                        "Não consegui marcar o visto no ATTO "
                        f"(mensagem {item['message_id']}): {exc}")
                    continue
                self.store.mark_outbound_read(
                    item["display_id"], item["message_id"])
                marked += 1
        if marked:
            self.guard.log_outbound(
                evento, quantidade=marked,
                chat_tail=str(chat_id)[-4:])
            self.note(
                f"Visto marcado no ATTO em {marked} mensagem(ns): "
                f"{motivo}")
        return marked

    def _mark_seen_from_reply(self, chat_id, display_id, message,
                              source="live"):
        """Visto fase 1, por inferência da resposta dela.

        Se ela respondeu na conversa depois da nossa saída entregue,
        ela viu as anteriores — PATCH read uma vez em cada saída
        aguardando (acumulativo). Não abre conversa para conferir e
        não marca a conversa dela como lida.
        """
        stamp = self._dm_stamp(message)
        reply_at = float(stamp) if stamp else None
        if source == "resync" and reply_at is None:
            # Replay sem horário confiável pode ser resposta antiga
            # entregue tarde: não prova visto de saída posterior.
            return 0
        before = reply_at if reply_at is not None else time.time()
        pending = self.store.pending_outbound_reads(
            chat_id=chat_id, display_id=display_id, before=before)
        return self._patch_seen_pending(
            chat_id, pending, "a pessoa respondeu na conversa",
            "visto_marcado_resposta")

    def _mark_seen_from_indicator(self, chat_id, messages):
        """Visto fase 2: indicador escrito "Visto"/"Seen" na conversa.

        O TikSocket (patch 0009) devolve read=True na nossa mensagem
        quando o indicador de status aparece logo depois dela (fora
        da bolha; palavra "visto" digitada não conta). Aqui só marca
        saída aguardando que casa com a mensagem vista: pelo id do
        TikTok (acumulativo até ela) ou, sem id casando, entregue até
        o horário da mensagem vista (+1 min da precisão do TikTok).
        Sem indicador ou sem casamento confiável, não inventa visto:
        ausência pode ser só Read status desligado do outro lado.
        """
        chat_id = str(chat_id or "")
        if not chat_id or not messages:
            return 0
        read_mine = [m for m in messages
                     if isinstance(m, dict) and m.get("from_me")
                     and m.get("read")]
        if not read_mine:
            return 0
        pending = self.store.pending_outbound_reads(chat_id=chat_id)
        if not pending:
            return 0
        read_ids = set()
        for message in read_mine:
            for key in ("id", "server_id", "server"):
                if message.get(key):
                    read_ids.add(str(message[key]))
        matched = [p for p in pending
                   if p.get("tiktok_id")
                   and str(p["tiktok_id"]) in read_ids]
        if matched:
            cutoff = max(p["delivered_at"] for p in matched)
            chosen = [p for p in pending
                      if p["delivered_at"] <= cutoff]
        else:
            stamps = [float(self._dm_stamp(m)) for m in read_mine
                      if self._dm_stamp(m)]
            if not stamps:
                return 0
            cutoff = max(stamps) + 60
            chosen = [p for p in pending
                      if p["delivered_at"] <= cutoff]
        if not chosen:
            return 0
        return self._patch_seen_pending(
            chat_id, chosen,
            "o TikTok mostrou o visto escrito na conversa",
            "visto_marcado_indicador")

    def _seen_carona(self, chat_id, messages):
        """Carona: leitura que já abriu a conversa confere o visto.

        Falha aqui nunca trava recebimento/envio: só registra.
        """
        try:
            return self._mark_seen_from_indicator(chat_id, messages)
        except Exception as exc:  # noqa: BLE001
            self.note(f"Não consegui conferir o visto escrito: {exc}")
            return 0

    def seen_watch_enabled(self):
        return bool(getattr(self.config, "seen_watch_enabled", True))

    def check_seen_once(self, limit=None):
        if not _HEAVY_SCAN_LOCK.acquire(blocking=False):
            return 0
        try:
            return self._check_seen_once(limit=limit)
        finally:
            _HEAVY_SCAN_LOCK.release()

    def _check_seen_once(self, limit=None):
        """Vigia leve do visto silencioso, uma rodada.

        Só conversa com saída aguardando visto e SEM não-lidas
        nossas (abrir marcaria a mensagem dela como lida e mostraria
        para ela que lemos). Poucas por rodada, nunca durante envio,
        descanso por conversa depois de conferir. A carona nas
        leituras que já acontecem (resync/painel/envio) continua
        valendo mesmo com esta vigia desligada.
        """
        if (not self.robot_enabled() or not self.heavy_reads_enabled()
                or not self.seen_watch_enabled()):
            return 0
        if not self.guard.allow_query() or self._sends_active > 0:
            return 0
        limit = max(1, min(int(
            self._seen_watch_limit if limit is None else limit), 1))
        pending_chats = self.store.pending_outbound_read_chats(limit=5)
        now_prune = time.monotonic()
        self._seen_checked_until = {
            k: v for k, v in self._seen_checked_until.items()
            if v > now_prune}
        if not pending_chats:
            return 0
        now = time.monotonic()
        due = [c for c in pending_chats
               if self._seen_checked_until.get(c, 0) <= now]
        if not due:
            return 0
        try:
            chats = self.tiktok.chats()
        except Exception as exc:  # noqa: BLE001
            if self._guard_logged_out(exc, "ponte-visto"):
                self.note("Sessão caiu (logged_out): visto parado")
            return 0
        unread = {}
        for chat in chats or []:
            if isinstance(chat, dict) and chat.get("id"):
                unread[str(chat["id"])] = bool(chat.get("unread"))
        marked = 0
        checked = 0
        for chat_id in due:
            if checked >= limit:
                break
            if self._sends_active > 0 or not self.robot_enabled():
                break
            if chat_id not in unread or unread[chat_id]:
                # Fora da lista ou com não-lida nossa: não abre.
                # Descanso curto para não relistar toda hora.
                self._seen_checked_until[chat_id] = now + 300
                continue
            checked += 1
            self._seen_checked_until[chat_id] = (
                now + self._seen_check_cooldown)
            try:
                messages = self.tiktok.messages(chat_id)
            except Exception as exc:  # noqa: BLE001 - visível, sem rajada
                if self._guard_logged_out(exc, "ponte-visto"):
                    self.note("Sessão caiu (logged_out): visto parado")
                    break
                self.note(
                    "Não consegui conferir o visto de uma conversa: "
                    f"{exc}")
                continue
            marked += self._mark_seen_from_indicator(
                chat_id, self._sort_dm_messages(messages))
        return marked

    def _confirm_echo(self, chat, message):
        """Eco from_me casa por client_id explícito ou chat+texto."""
        chat_id = str((chat or {}).get("id") or message.get("chat_id") or "")
        explicit = ""
        for key in ("client_id", "client_msg_id", "local_id", "echo_id"):
            if message.get(key):
                explicit = str(message[key]); break
        text = self._norm_text(message.get("text"))
        now = time.monotonic()
        with self._echo_lock:
            candidates = [
                (cid, e) for cid, e in self._echo_pending.items()
                if not e["confirmed"] and e["expires"] > now]
            match = None
            for cid, entry in candidates:
                if explicit and cid == explicit:
                    match = (cid, entry); break
            if match is None and chat_id and text:
                for cid, entry in candidates:
                    if entry["chat_id"] == chat_id and entry["text"] == text:
                        match = (cid, entry); break
            if match is None:
                return False
            client_id, entry = match
            entry["confirmed"] = True
            entry["event"].set()
        ids = self._dm_ids(message)
        self.guard.log_outbound(
            "envio_confirmado_eco", message_id=entry.get("message_id"),
            chat_tail=chat_id[-4:])
        self.note(f"Entrega confirmada pelo eco do TikTok (chat ...{chat_id[-4:]})")
        self._patch_delivery(entry, "delivered", ids[0] if ids else client_id)
        return True

    def _send_dm_attempts(self, display_id, chat_id, content, message_id, client_id, notify=True, queue_retry=True):
        entry = self._register_echo(client_id, chat_id, content, display_id, message_id)
        tried_resolve = False
        for attempt in (1, 2, 3):
            try:
                self.guard.log_outbound(
                    "envio_tentativa", tentativa=attempt, message_id=message_id,
                    chat_tail=str(chat_id)[-4:],
                )
                result = self.tiktok.send_message(chat_id, content, client_id=client_id)
                # Igual à caixinha local: se o TikSocket devolveu sem erro, a
                # bolha já apareceu na conversa. `pending` só avisa que o
                # TikTok não mostrou o msg-<id> de confirmação no DOM em 12 s
                # (acontece sempre em algumas sessões); não é falha e não
                # pode virar aviso de erro nem retry (duplicaria).
                pending = isinstance(result, dict) and bool(result.get("pending"))
                if pending and not entry["confirmed"] and self._echo_confirm_wait > 0:
                    entry["event"].wait(self._echo_confirm_wait)
                confirmacao = ("eco_tiktok" if entry["confirmed"] else
                               "bolha_pendente" if pending else "servidor")
                # Bolha vista (pending) ou servidor: confirma no ATTO já,
                # senão ele marca falha aos 60 s mesmo com a DM enviada.
                result_id = result.get("id") if isinstance(result, dict) else None
                self._patch_delivery(entry, "delivered", result_id or client_id)
                self.counters["enviada"] += 1
                self.record_message("enviada",chat_id,content)
                self.last_send_at = self._now()
                self.guard.log_outbound(
                    "envio_entregue", tentativa=attempt, message_id=message_id,
                    confirmacao=confirmacao,
                )
                self.note(
                    f"Resposta enviada no TikTok (chat ...{str(chat_id)[-4:]})"
                    + (" — bolha apareceu; confirmação do servidor pendente"
                       if pending else "")
                )
                return True, ""
            except Exception as exc:  # noqa: BLE001
                status = getattr(exc, "status", None)
                if entry["confirmed"]:
                    # Eco chegou apesar do erro: enviada, sem repetir.
                    self._patch_delivery(entry, "delivered", client_id)
                    self.counters["enviada"] += 1
                    self.record_message("enviada", chat_id, content)
                    self.last_send_at = self._now()
                    return True, ""
                if status == 0:
                    # Incerto: espera o eco, nunca redigita (duplicaria).
                    if self._echo_confirm_wait > 0:
                        entry["event"].wait(self._echo_confirm_wait)
                    if entry["confirmed"]:
                        self._patch_delivery(entry, "delivered", client_id)
                        self.counters["enviada"] += 1
                        self.record_message("enviada", chat_id, content)
                        self.last_send_at = self._now()
                        self.guard.log_outbound(
                            "envio_entregue", tentativa=attempt,
                            message_id=message_id, confirmacao="eco_tiktok")
                        return True, ""
                    self.counters["erro"] += 1
                    self.last_error = str(exc)
                    self.guard.log_outbound(
                        "envio_incerto", tentativa=attempt,
                        message_id=message_id)
                    erro = ("envio demorou demais e não confirmei a bolha; "
                            "confira a conversa no TikTok antes de tentar "
                            "de novo, para não duplicar")
                    self.note(f"Envio incerto no TikTok: {erro}")
                    if notify:
                        self._notify_agent(display_id, f"Não confirmei o envio no TikTok: {erro}")
                    return False, erro
                # Retry seguro: só erro explícito 502/503 do TikSocket,
                # com o MESMO client_id — o TikSocket deduplica por
                # client_id e confere a bolha antes de redigitar.
                # Timeout (status 0) nunca repete: resultado incerto.
                # Queue timeout = nada foi digitado, mas a leitura
                # longa ainda segura a página: espera antes de repetir,
                # senão a 2ª tentativa estoura igual (long read).
                if attempt < 3 and status in (502, 503):
                    # Erro genérico repete 1x (como antes); queue
                    # timeout ganha a 3ª tentativa após a espera.
                    queue_timeout = "queue timeout" in str(exc).lower()
                    if attempt == 2 and not queue_timeout:
                        pass
                    else:
                        self.guard.log_outbound(
                            "envio_retry", tentativa=attempt, status=status,
                            message_id=message_id,
                        )
                        if queue_timeout and self._send_retry_delay > 0:
                            time.sleep(self._send_retry_delay)
                        continue
                # 404: chat não achado na lista (id velho/mudou). Nada
                # foi digitado; resolve o id atual e repete 1x com o
                # mesmo client_id. Sem resolução certa, falha visível.
                if status == 404 and not tried_resolve:
                    tried_resolve = True
                    resolved = self._resolve_chat_id(display_id, chat_id)
                    if resolved:
                        self.guard.log_outbound(
                            "envio_chat_resolvido", tentativa=attempt,
                            message_id=message_id,
                            chat_tail=str(resolved)[-4:])
                        chat_id = resolved
                        continue
                self.counters["erro"] += 1
                self.last_error = str(exc)
                self.guard.log_outbound(
                    "envio_falhou", tentativa=attempt, status=status,
                    codigo=getattr(exc, "code", "") or type(exc).__name__,
                    message_id=message_id,
                )
                self.note(f"Resposta NÃO enviada no TikTok: {self._friendly_error(exc)}")
                self._guard_logged_out(exc, "ponte-envio")
                erro = self._friendly_error(exc)
                self._patch_delivery(entry, "failed", error=erro)
                # Reenvio automático SEGURO: só falha certa de não
                # envio entra na fila persistente (502/503 com o
                # mesmo client_id, que o TikSocket deduplica antes
                # de redigitar; 404 = nada foi digitado). Timeout/
                # incerto (status 0) nunca entra — tratado acima.
                queued = False
                if (queue_retry and status in (502, 503, 404)
                        and isinstance(message_id, int)):
                    queued = self.store.enqueue_send_retry(
                        client_id, display_id, message_id, chat_id,
                        content, error=erro,
                        delay=self._send_retry_delays[0])
                    if queued:
                        self.guard.log_outbound(
                            "envio_reenvio_agendado", status=status,
                            message_id=message_id,
                            espera_s=int(self._send_retry_delays[0]))
                        self.note(
                            "Reenvio automático agendado: vou tentar "
                            "de novo sozinho sem duplicar "
                            f"(mesmo client_id, mensagem {message_id})")
                if notify:
                    self._notify_agent(
                        display_id,
                        f"Não consegui enviar no TikTok: {erro}"
                        + (" — vou tentar de novo sozinho em alguns "
                           "minutos, sem você precisar reenviar."
                           if queued else ""),
                    )
                return False, erro

    def process_send_retries_once(self, now=None, limit=5):
        """Uma rodada da fila persistente de reenvio seguro.

        Só entra falha certa (ver _send_dm_attempts); aqui repete
        com o MESMO client_id, espera crescente entre rodadas e
        limite de rodadas. Sucesso confirma delivered no ATTO e
        sai da fila; esgotou, falha final visível. Incerto no meio
        do caminho sai da fila na hora (nunca repete às cegas).
        """
        if not self.robot_enabled() or not self.guard.allow_query():
            return 0
        if self._sends_active > 0:
            return 0
        now = time.time() if now is None else float(now)
        done = 0
        for item in self.store.due_send_retries(now=now, limit=limit):
            if self._sends_active > 0 or not self.robot_enabled():
                break
            attempts = int(item["attempts"]) + 1
            self.guard.log_outbound(
                "envio_reenvio_tentativa", tentativa=attempts,
                message_id=item["message_id"],
                chat_tail=str(item["chat_id"])[-4:])
            self._send_begin()
            try:
                ok, erro = self._send_dm_attempts(
                    item["display_id"], item["chat_id"], item["content"],
                    item["message_id"], item["client_id"], notify=False,
                    queue_retry=False)
            finally:
                self._send_end()
            if ok:
                self.store.finish_send_retry(item["client_id"])
                self.note(
                    "Reenvio automático conseguiu: mensagem "
                    f"{item['message_id']} entregue no TikTok")
                done += 1
                continue
            uncertain = "não confirmei" in (erro or "") or \
                "incerto" in (erro or "")
            if uncertain or attempts >= self._send_retry_max_rounds:
                self.store.update_send_retry(
                    item["client_id"], attempts, now, error=erro,
                    state="failed", now=now)
                self.guard.log_outbound(
                    "envio_reenvio_esgotado", tentativa=attempts,
                    message_id=item["message_id"],
                    motivo="incerto" if uncertain else "limite")
                self.note(
                    "Reenvio automático parou "
                    f"(mensagem {item['message_id']}): {erro}")
                self._notify_agent(
                    item["display_id"],
                    "Não consegui enviar no TikTok mesmo tentando de "
                    f"novo sozinho: {erro}. Confira a conversa antes "
                    "de reenviar na mão, para não duplicar.")
                continue
            delay = self._send_retry_delays[
                min(attempts, len(self._send_retry_delays) - 1)]
            self.store.update_send_retry(
                item["client_id"], attempts, now + delay, error=erro,
                state="pending", now=now)
            self.note(
                "Reenvio automático ainda não conseguiu "
                f"(mensagem {item['message_id']}); próxima tentativa "
                f"em {int(delay)}s")
        return done

    def _patch_comment_reply_status(self, display_id, message_id,
                                    status, error=None):
        if not display_id or not isinstance(message_id, int):
            return False
        source_id = self.store.get_source_by_display(display_id)
        if not source_id:
            return False
        try:
            self.chatwoot.update_message_status(
                source_id, display_id, message_id, status,
                external_error=error)
            return True
        except Exception as exc:  # noqa: BLE001 - aviso continua
            self.note(
                "Não consegui marcar a bolha da resposta de "
                f"comentário no ATTO: {exc}")
            return False

    def _reply_comment(self, display_id, post_id, comment_id, content, message_id):
        # Resposta dela no ATTO volta como resposta ao comentário.
        # Sem id/vídeo reais: falha visível na bolha + aviso, nunca
        # vira DM nem nota privada.
        def _fail(texto, motivo):
            self.counters["erro"] += 1
            self.last_error = texto
            self.guard.log_outbound(
                "envio_falhou", motivo=motivo, message_id=message_id)
            self._patch_comment_reply_status(
                display_id, message_id, "failed", error=texto)
            self._notify_agent(display_id, texto)
        if not content:
            return
        if not post_id or not comment_id or str(comment_id).startswith(
                ("notice:", "studio-sem-id:")):
            _fail(
                "Não consegui responder no TikTok: este comentário "
                "chegou sem o identificador real do comentário/vídeo, "
                "então não respondo no escuro nem viro DM. Abra a "
                "aba de comentários do TikTok Studio para responder "
                "por lá.",
                "sem_identificador_comentario")
            return
        if len(content) > COMMENT_MAX_CHARS:
            _fail(
                f"Sua resposta tinha {len(content)} caracteres e não "
                f"foi enviada: o TikTok só aceita até "
                f"{COMMENT_MAX_CHARS} caracteres na resposta de "
                "comentário. Resuma e envie de novo.",
                "comentario_longo")
            return
        existing = self.store.get_comment_inbox(comment_id)
        if (existing and existing["state"] == "respondido") or \
                self.store.get_state(
                    f"comment_auto_replied:{comment_id}"):
            _fail(
                "Este comentário já está marcado como respondido; "
                "não enviei de novo para não duplicar.",
                "comentario_ja_respondido")
            return
        if not self.robot_enabled():
            _fail(
                "Não consegui responder o comentário no TikTok: o "
                "robô está desligado no painel.",
                "robo_desligado")
            return
        self._send_begin()
        try:
            self.comment_actions.reply_comment(post_id, comment_id, content)
            self.counters["enviada"] += 1
            self.last_send_at = self._now()
            now = time.time()
            self.store.set_state(
                f"comment_auto_replied:{comment_id}", str(now))
            if existing:
                self.store.set_comment_state(
                    comment_id, "respondido",
                    reason="respondido pelo ATTO", replied_at=now)
                if existing.get("author"):
                    self.store.set_state(
                        f"comment_auto_person:{post_id}:"
                        f"{existing['author'].lower()}", str(now))
            self._patch_comment_reply_status(
                display_id, message_id, "delivered")
            self.note(
                f"Resposta de comentário enviada no TikTok ({comment_id})")
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-envio")
            _fail(
                "Não consegui responder o comentário no TikTok: "
                f"{self._friendly_error(exc)}",
                "resposta_comentario_falhou")
        finally:
            self._send_end()
    def _notify_agent(self, display_id, text):
        """Cria uma mensagem de entrada na conversa para a agente ver."""
        if not display_id:
            self.note(f"Aviso não entregue (sem conversa): {text}")
            return
        source_id = self.store.get_source_by_display(display_id)
        if not source_id:
            self.note(f"Aviso não entregue (sem contato p/ conversa {display_id}): {text}")
            return
        try:
            self.chatwoot.create_message(
                source_id,
                display_id,
                text,
                echo_id=f"ponte-aviso-{uuid.uuid4().hex[:12]}",
            )
        except Exception as exc:  # noqa: BLE001
            self.note(f"Não consegui avisar a agente na conversa {display_id}: {exc}")

    # -- sessão caiu: avisa a equipe dentro do Chatwoot --------------------

    def _disconnect_alert(self):
        if self._disconnect_alert_sent:
            return
        self._disconnect_alert_sent = True
        if not self.has_inbox():
            self.note("Sessão do TikTok caiu, mas não há caixa cadastrada para avisar")
            return
        self.note("Sessão do TikTok caiu — avisando a equipe no Chatwoot")
        try:
            self.chatwoot.ensure_contact(STATUS_SOURCE_ID, "TikTok — status")
            display_id = self.chatwoot.ensure_conversation(
                STATUS_SOURCE_ID, {"tiktok_tipo": "status"}
            )
            if display_id:
                self.chatwoot.create_message(
                    STATUS_SOURCE_ID,
                    display_id,
                    "O robô do TikTok desconectou. Abra a página de status da ponte "
                    "e escaneie o QR de novo com o celular.",
                    echo_id=f"ponte-status-{int(time.time())}",
                )
        except Exception as exc:  # noqa: BLE001
            self.note(f"Não consegui avisar a desconexão no Chatwoot: {exc}")

    # -- página de status ---------------------------------------------------

    def _ghost_free(self, state):
        """QR/prompt guardados, só no estado em que eles fazem sentido.

        Fora de "qr" não se reinjeta QR velho e fora de "verify" não se
        reinjeta prompt velho: era isso que fazia a página mostrar QR
        fantasma depois da verificação (e vice-versa)."""
        return {
            "qr": self.last_qr if state == "qr" else {},
            "prompt": self.last_prompt if state == "verify" else {},
        }

    def login_display(self):
        """Estado atual do login para a página de status.

        Serializado com as ações de login pela mesma trava: enquanto um
        código está sendo enviado (pode levar dezenas de segundos), a
        consulta espera um pouco e, se não liberar, devolve a última
        vista conhecida marcada como ocupada — nunca QR/prompt de outro
        estado."""
        if not self.robot_enabled():
            view = dict(self._last_login_view or {})
            view.update({"state": "desligado", "qr": {}, "prompt": {},
                         "robot_enabled": False,
                         "guard_status": "Desligado",
                         "guard_connected": False,
                         "guard_stopped": False})
            return view
        if not self._login_lock.acquire(timeout=3):
            view = dict(self._last_login_view or {})
            view.setdefault("state", self._last_login_state)
            ghosts = self._ghost_free(str(view.get("state") or ""))
            if not view.get("qr"):
                view["qr"] = ghosts["qr"]
            if not view.get("prompt"):
                view["prompt"] = ghosts["prompt"]
            view["busy"] = True
            return view
        try:
            return self._login_display_locked()
        finally:
            self._login_lock.release()

    def _login_display_locked(self):
        try:
            view = self.tiktok.login_state()
        except Exception as exc:  # noqa: BLE001
            ghosts = self._ghost_free(self._last_login_state)
            return {
                "error": str(exc),
                "state": self._last_login_state,
                "qr": ghosts["qr"],
                "prompt": ghosts["prompt"],
            }
        if not isinstance(view, dict):
            ghosts = self._ghost_free(self._last_login_state)
            return {
                "error": "resposta inesperada do TikSocket",
                "state": self._last_login_state,
                "qr": ghosts["qr"],
                "prompt": ghosts["prompt"],
            }
        view = dict(view)
        state = str(view.get("state") or "")
        self._last_login_state = state
        if state == "open":
            self.connection = "aberto"
        elif state == "qr":
            self.connection = "qr"
        elif state == "verify":
            self.connection = "verificacao"
        # Cache só do estado atual: saiu de "qr", o QR guardado morre;
        # saiu de "verify", o prompt guardado morre.
        if state == "qr" and view.get("qr"):
            self.last_qr = view.get("qr")
        if state != "qr":
            self.last_qr = None
        if state == "verify" and view.get("prompt"):
            self.last_prompt = view.get("prompt")
        if state != "verify":
            self.last_prompt = None
        if state == "qr":
            # Segura o mesmo QR por QR_CACHE_SECONDS: cada consulta ao
            # TikSocket pode devolver um QR novo e a página ficaria
            # trocando o código na tela, sem tempo de escanear.
            now = time.time()
            fresh_qr = view.get("qr") or {}
            if self._qr_cache and now - self._qr_cache_at < QR_CACHE_SECONDS:
                view["qr"] = self._qr_cache
                self.last_qr = self._qr_cache
            elif fresh_qr.get("image"):
                self._qr_cache = fresh_qr
                self._qr_cache_at = now
        else:
            self._qr_cache = None
            self._qr_cache_at = 0.0
            # QR fresco fora do estado "qr" é resto da tela anterior:
            # não mostrar (a pessoa escanearia um QR já consumido).
            view["qr"] = {}
        if state in ("open", "aberto"):
            view["prompt"] = {}
        # Reinjeta só o que pertence ao estado atual (a consulta pode
        # vir sem QR/prompt num instante de transição).
        if state == "qr" and not view.get("qr"):
            view["qr"] = self.last_qr or {}
        if state == "verify" and not view.get("prompt"):
            view["prompt"] = self.last_prompt or {}
        view.setdefault("qr", {})
        view.setdefault("prompt", {})
        # Status real da trava junto da vista: "open" não vira Conectado.
        view["guard_status"] = self.guard.status_text()
        view["guard_connected"] = self.guard.is_connected()
        view["guard_stopped"] = not self.guard.allow_query()
        if self._is_logged_out(view.get("status")) or self._is_logged_out(
            view.get("error")
        ):
            self._confirm_logged_out("ponte-login-state")
            view["guard_status"] = self.guard.status_text()
            view["guard_connected"] = False
            view["guard_stopped"] = True
        self._last_login_view = dict(view)
        return view

    def _login_action_lock(self, o_que):
        """Trava das ações de login sem fila: se já há uma em andamento,
        erro visível na hora em vez de enfileirar um segundo toque."""
        if not self._login_lock.acquire(blocking=False):
            raise RuntimeError(
                f"já há uma ação de login em andamento — aguarde terminar "
                f"antes de {o_que}; não clique de novo"
            )

    def tap_email_option(self):
        """Toca na opção "Email" da janela de verificação do TikTok, para
        ele enviar o código por email. Quando o TikTok lista os botões,
        clica o Email pelo número (não erra quando o modal muda de lugar);
        quando não lista — o caso comum nessa janela — toca na posição
        onde o Email aparece (0.50, 0.55, a mesma do painel do Chatwoot)."""
        self._login_action_lock("pedir o código por email outra vez")
        try:
            self.guard.manual_resume()  # retomada manual explícita dela
            self._disconnect_alert_sent = False
            view = self.login_display()
            prompt = view.get("prompt") or {}
            for pos, button in enumerate(prompt.get("buttons") or []):
                # O TikTok escreve "E-mail" (com hífen) e às vezes só o
                # endereço mascarado: "email" puro não casava e caía no
                # toque por coordenada, que errava o botão.
                label = str(button.get("label") or "").strip().lower()
                compact = label.replace("-", "").replace(" ", "")
                if "email" in compact or "@" in label:
                    index = button.get("i")
                    self.tiktok.press(int(index) if index is not None else pos)
                    return
            self.tiktok.tap(0.5, 0.55)
        finally:
            self._login_lock.release()

    def request_new_qr(self):
        """Pede um QR novo ao TikSocket e limpa QR/prompt guardados, para
        a página não mostrar o antigo (nem prompt fantasma) enquanto o
        novo não chega."""
        self._login_action_lock("pedir outro QR")
        try:
            now = time.monotonic()
            if (self._login_flow_started_at
                    and now - self._login_flow_started_at < LOGIN_FLOW_SINGLE_SECONDS
                    and self.guard.allow_query()):
                self.guard.log_outbound(
                    "qr_concorrente_ignorado", process="ponte-login")
                self.note("QR ja em andamento: pedido repetido ignorado para nao derrubar o login")
                return {"state": "qr", "status": "login_em_andamento",
                        "qr": self.last_qr or {}}
            self._login_flow_started_at = now
            self.guard.manual_resume()  # retomada manual; não marca conectado
            self._disconnect_alert_sent = False
            self._qr_cache = None
            self._qr_cache_at = 0.0
            self.last_qr = None
            self.last_prompt = None
            self._last_login_view = None
            self.code_screenshot = None
            self.code_screenshot_at = 0.0
            try:
                result = self.tiktok.request_qr()
            except Exception:
                # Falhou: libera o próximo clique na hora, senão a trava
                # de 90s ignora a nova tentativa em silêncio e a tela
                # fica sem QR e sem erro (relato ReLttk 2026-12-31).
                self._login_flow_started_at = None
                raise
            if isinstance(result, dict) and (result.get("qr") or {}).get("image"):
                self.last_qr = result["qr"]
                self.connection = "qr"
            return result
        finally:
            self._login_lock.release()

    def delete_session_and_new_qr(self):
        """Excluir sessão do robô e gerar QR novo (confirmação na tela).

        Apaga só a sessão salva no robô — conversas, caixa e dados do
        ATTO não são tocados. Falha volta visível em português e
        libera o próximo clique na hora.
        """
        self._login_action_lock("excluir a sessão outra vez")
        try:
            self.guard.manual_resume()
            self._disconnect_alert_sent = False
            self._qr_cache = None
            self._qr_cache_at = 0.0
            self.last_qr = None
            self.last_prompt = None
            self._last_login_view = None
            self._login_flow_started_at = time.monotonic()
            try:
                result = self.tiktok.delete_session()
            except Exception as exc:
                self._login_flow_started_at = None
                detalhe = str(exc)
                if "404" in detalhe or "not found" in detalhe.lower():
                    raise RuntimeError(
                        "este robô ainda não tem excluir sessão — "
                        "atualize o robô e a ponte juntos e tente de novo"
                    ) from exc
                raise RuntimeError(
                    "não consegui excluir a sessão e gerar QR novo: "
                    f"{detalhe}") from exc
            if isinstance(result, dict) and (result.get("qr") or {}).get("image"):
                self.last_qr = result["qr"]
                self.connection = "qr"
            self.note("Sessão do robô excluída pelo painel; QR novo pedido")
            return result
        finally:
            self._login_lock.release()

    def submit_code(self, code):
        """Envia o código de verificação ao TikTok pelo TikSocket.

        Sucesso só com prova completa do robô: código digitado no campo
        (code_typed) E botão de confirmação clicado (clicked). Robô
        velho, que não devolve esses campos, é erro visível pedindo
        atualizar ponte e robô juntos — nunca "enviado" sem clique, que
        era o defeito original (Enter no vazio respondendo sucesso).
        A foto-prova (campo mascarado) é guardada mesmo quando o clique
        falha, para a página mostrar onde parou. O código em si nunca
        vai para log.
        """
        digits = re.sub(r"\D+", "", str(code or ""))
        if not (4 <= len(digits) <= 12):
            raise ValueError("código inválido: confira os dígitos e tente de novo")
        self._login_action_lock("enviar o código outra vez")
        try:
            self.guard.manual_resume()  # retomada manual; não marca conectado
            self._disconnect_alert_sent = False
            try:
                result = self.tiktok.submit_code(digits)
            except Exception as exc:
                self.note(f"Código de verificação NÃO enviado ao TikTok: {exc}")
                raise
            result = result if isinstance(result, dict) else {}
            shot = result.get("code_screenshot") or ""
            if isinstance(shot, str) and shot.startswith("data:image/") and "," in shot:
                try:
                    self.code_screenshot = base64.b64decode(shot.split(",", 1)[1])
                    self.code_screenshot_at = time.time()
                except ValueError:
                    self.code_screenshot = None
                    self.code_screenshot_at = 0.0
            if result.get("code_typed") is not True or result.get("clicked") is not True:
                if "code_typed" not in result or "clicked" not in result:
                    detalhe = (
                        "o robô não confirmou digitação e clique (robô "
                        "desatualizado?) — atualize a ponte e o robô juntos; "
                        "o código NÃO foi confirmado como enviado"
                    )
                elif result.get("code_typed") is not True:
                    detalhe = (
                        "o robô não conseguiu digitar o código na tela do "
                        "TikTok — o código NÃO foi enviado"
                    )
                else:
                    detalhe = str(result.get("error") or "").strip() or (
                        "o botão de confirmação do TikTok não foi clicado — "
                        "o código NÃO foi enviado"
                    )
                self.note(f"Código de verificação NÃO enviado ao TikTok: {detalhe}")
                raise RuntimeError(detalhe)
            outcome = str(result.get("outcome") or "unknown")
            if outcome == "rejected":
                self.note(
                    "Código de verificação clicado no TikTok, mas recusado "
                    "(errado ou expirado) — confira e envie outro"
                )
            elif outcome == "accepted_or_advanced":
                # Registro sem código/token/cookie. Sessão salva é do
                # tiksocket (imagem externa): a ponte registra que não
                # enxerga o arquivo: sessao_salva fica para o tiksocket.
                self.guard.log_login_accepted(process="ponte")
                self._start_session_watch()
                self.note(
                    "Código de verificação digitado e confirmado no TikTok "
                    "(a tela avançou; foto mascarada na página da ponte)"
                )
            else:
                self.note(
                    "Código de verificação digitado e botão clicado no "
                    "TikTok; aguardando a confirmação dele"
                )
            return {
                "state": result.get("state") or "",
                "status": result.get("status") or "",
                "profile": result.get("profile") or {},
                "code_typed": True,
                "clicked": True,
                "clicked_via": str(result.get("clicked_via") or ""),
                "outcome": outcome,
                "has_code_screenshot": bool(self.code_screenshot),
            }
        finally:
            self._login_lock.release()

    # Espera por sessão após login aceito: só observa a trava (sem
    # consultar o TikTok por conta própria) e registra o resultado.
    _session_watch_timeout_s = 120
    _session_watch_interval_s = 2

    def _start_session_watch(self):
        self.guard.log_session_wait_start(
            timeout_s=self._session_watch_timeout_s, process="ponte")
        t = threading.Thread(target=self._watch_session, daemon=True)
        t.start()
        return t

    def _watch_session(self):
        started = time.time()
        while True:
            waited = time.time() - started
            if self.guard.is_connected():
                result = "leitura_autenticada"
            elif not self.guard.allow_query():
                result = "logged_out"
            elif waited >= self._session_watch_timeout_s:
                result = "prazo_esgotado_sem_sessao"
            else:
                time.sleep(self._session_watch_interval_s)
                continue
            self.guard.log_session_wait_result(
                result, waited_s=waited, process="ponte")
            self.note(f"Espera por sessão após login: {result} "
                      f"({int(waited)}s)")
            return result

    def code_screenshot_image(self):
        """Foto-prova do código digitado, se ainda fresca (10 min)."""
        if self.code_screenshot and time.time() - self.code_screenshot_at < 600:
            return self.code_screenshot
        return None
