"""Trava de status real da sessão TikTok (branch fix/status-conexao-real).

Regras (ordem da Gleice, 2026-12-24):
- "Conectado" só após leitura autenticada recente (ex.: me()/chats() ok).
  Estado "open" do stream, sozinho, NÃO é prova de login.
- Em logged_out: status "Desconectado", consultas param (poll, stream,
  probe, retry e envio), aviso uma única vez.
- Retomada só manual (ação explícita dela); mesmo após retomar, só volta
  a "Conectado" com nova leitura autenticada.
- Registros para a próxima queda sem token, cookie nem código: login
  aceito, sessão salva (sim/não + tamanho), volume montado, processo,
  IP público só como hash, user-agent resumido, primeira leitura
  autenticada e logged_out com horário.
"""

import hashlib
import logging
import time

AUTH_FRESH_SECONDS = 600  # leitura autenticada vale por 10 min


def ip_hash(ip):
    if not ip:
        return ""
    return hashlib.sha256(str(ip).encode()).hexdigest()[:12]


def ua_summary(user_agent):
    ua = str(user_agent or "")
    for token in ("Chrome/", "Chromium/", "Firefox/", "Safari/"):
        i = ua.find(token)
        if i >= 0:
            return ua[i:i + 24].split(" ")[0]
    return ua[:24]


class StatusGuard:
    def __init__(self, alert=None, clock=time.time, log=None):
        self._alert = alert
        self._clock = clock
        self.log = log or logging.getLogger("ponte.status")
        self._last_auth_at = None
        self._stopped = False
        self._alert_sent = False
        self._first_auth_logged = False
        self.logged_out_at = None
        self.events = []

    # -- registros seguros (sem segredo) --------------------------------
    def _record(self, event, **fields):
        safe = {k: v for k, v in fields.items()
                if k not in ("token", "cookie", "cookies", "code", "secret")}
        line = {"event": event, "at": int(self._clock()), **safe}
        self.events.append(line)
        self.log.info("status_event %s", line)
        return line

    def log_login_accepted(self, process="", ip="", user_agent=""):
        return self._record("login_aceito", process=process,
                            ip_hash=ip_hash(ip), ua=ua_summary(user_agent))

    def log_session_saved(self, saved, size_bytes=0, volume_mounted=None,
                          process=""):
        return self._record("sessao_salva", saved=bool(saved),
                            size_bytes=int(size_bytes or 0),
                            volume_mounted=volume_mounted, process=process)

    def log_session_wait_start(self, timeout_s=120, process=""):
        return self._record("espera_sessao_inicio", timeout_s=int(timeout_s),
                            process=process)

    def log_session_wait_result(self, result, waited_s=0, process=""):
        return self._record("espera_sessao_resultado", result=str(result),
                            waited_s=int(waited_s), process=process)

    def log_outbound(self, event, process="ponte-envio", **fields):
        return self._record(event, process=process, **fields)

    def log_volume(self, mounted, process=""):
        return self._record("volume", mounted=bool(mounted), process=process)

    # -- estado ----------------------------------------------------------
    def mark_authenticated_read(self, process="", ip="", user_agent=""):
        """Chamar só após leitura autenticada de verdade (me/chats ok)."""
        if self._stopped:
            return False  # parado: leitura não religa sozinha
        self._last_auth_at = self._clock()
        if not self._first_auth_logged:
            self._first_auth_logged = True
            self._record("primeira_leitura_autenticada", process=process,
                         ip_hash=ip_hash(ip), ua=ua_summary(user_agent))
        return True

    def is_connected(self):
        if self._stopped or self._last_auth_at is None:
            return False
        return self._clock() - self._last_auth_at <= AUTH_FRESH_SECONDS

    def status_text(self):
        if self._stopped:
            return "Desconectado"
        return "Conectado" if self.is_connected() else "Desconhecido"

    def allow_query(self):
        """Poll/stream/probe/retry/envio só consultam se não estiver parado."""
        return not self._stopped

    def on_logged_out(self, process=""):
        if self._stopped:
            return False  # já parado: sem novo aviso, sem nova consulta
        self._stopped = True
        self.logged_out_at = self._clock()
        self._record("logged_out", process=process)
        if not self._alert_sent:
            self._alert_sent = True
            if self._alert:
                self._alert("Desconectado: sessão do TikTok caiu; "
                            "consultas paradas até retomada manual.")
        return True

    def manual_resume(self):
        """Retomada só por ação manual explícita. Não marca conectado.

        Repetir retomada sem estar parado nao apaga leitura autenticada
        recente (QR repetido nao derruba status/sessao boa).
        """
        if not self._stopped and self._last_auth_at is not None:
            self._record("retomada_ignorada_sessao_viva")
            return False
        self._stopped = False
        self._alert_sent = False
        self._last_auth_at = None
        self._first_auth_logged = False
        self._record("retomada_manual")
        return True
