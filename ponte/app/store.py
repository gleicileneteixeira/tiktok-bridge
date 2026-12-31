"""Banco local da ponte (SQLite WAL, só stdlib, sem Postgres).

Decisão da Gleice (2026-12-26): banquinho interno SQLite guardando os
IDs das mensagens para sempre. A tabela delivered NUNCA é limpa nem
expira: ID/fingerprint registrado barra replay para sempre, atravessa
reinício no volume de dados. A única remoção é release_delivered,
que desfaz só a reserva ainda não confirmada de uma entrega que
falhou (para poder tentar de novo); registro confirmado ou de
histórico (chatwoot_message_id = 0) nunca é apagado.

Guarda o estado do fluxo atual single-account:
- o que já foi entregue no Chatwoot (anti-duplicata);
- o mapa conversa do TikTok -> conversa do Chatwoot;
- estado interno (ex.: primeira varredura de comentários já feita);
- o cadastro da caixa entregue pelo Chatwoot (POST /register-inbox).

E, desde a migração multi-conta, o alicerce da API/painel:
- tiktok_accounts / chatwoot_connections (conta e conexão padrão são
  criadas a partir do registro atual, sem tocar no fluxo em produção);
- api_keys (só o hash da chave), webhook_endpoints, events (outbox) e
  audit_logs;
- account_id/connection_id nas tabelas existentes, preenchidos com a
  conta/conexão padrão para os dados que já existiam.

A migração é idempotente e roda na abertura do banco: banco antigo
ganha tabelas/colunas novas sem perder linha nenhuma; banco novo já
nasce com tudo. O fluxo atual continua lendo o cadastro da caixa da
tabela state, exatamente como antes — a conexão padrão é um espelho.

Segredos de conexão: se BRIDGE_MASTER_KEY estiver definida, o secret
da caixa é gravado criptografado em chatwoot_connections
(secret_encrypted). Sem a chave, a coluna fica NULL e o secret segue
só na tabela state, como hoje. Nunca grave secret em texto puro nas
tabelas novas.
"""

import base64
import hashlib
import hmac
import os
import sqlite3
import threading
import time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS delivered (
    kind TEXT NOT NULL,
    tiktok_id TEXT NOT NULL,
    chatwoot_message_id INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kind, tiktok_id)
);
CREATE TABLE IF NOT EXISTS conversations (
    tiktok_chat_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    display_id INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comment_conversations (
    tiktok_comment_id TEXT PRIMARY KEY,
    display_id INTEGER NOT NULL,
    post_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS display_map (
    display_id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- Saídas já entregues no TikTok aguardando o "visto" no ATTO
-- (fase 1: visto inferido quando a pessoa responde na conversa).
-- Diferente de delivered, esta tabela EXPIRA (~7 dias): ela não é
-- registro anti-replay, é só a fila do tique de visto. Apagar daqui
-- nunca apaga ID de entrega nem volume.
CREATE TABLE IF NOT EXISTS outbound_read_pending (
    display_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    chat_id TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    tiktok_id TEXT NOT NULL DEFAULT '',
    client_id TEXT NOT NULL DEFAULT '',
    delivered_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    read_at REAL,
    PRIMARY KEY (display_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_outbound_read_pending_chat
    ON outbound_read_pending (chat_id, read_at, delivered_at);
-- Fronteira de histórico por conversa: mensagem original até aqui é
-- passado já registrado; não entra no ATTO como se fosse de hoje.
CREATE TABLE IF NOT EXISTS dm_frontiers (
    chat_id TEXT PRIMARY KEY,
    frontier_at REAL NOT NULL,
    updated_at TEXT NOT NULL
);
-- Webhook de saída já processado (anti-replay atravessa reinício;
-- antes era só memória e replay após reiniciar reenviava a bolha).
CREATE TABLE IF NOT EXISTS outbound_webhooks (
    message_id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL
);
-- Caixa de comentários do painel: leitura sempre viva, mesmo com a
-- automática desligada. Cada comentário visto fica registrado com
-- estado (novo/aguardando/respondido/antigo/ignorado/sem_gatilho/
-- falha) para filtro, backlog e anti-repetição atravessarem
-- reinício. Comentário só vai para o ATTO conforme o filtro que
-- ela escolher no painel; a conversa de comentário é separada da DM.
CREATE TABLE IF NOT EXISTS comment_inbox (
    comment_id TEXT PRIMARY KEY,
    post_id TEXT NOT NULL DEFAULT '',
    post_url TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    nickname TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    comment_url TEXT NOT NULL DEFAULT '',
    liked INTEGER,
    liked_at REAL,
    liked_source TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    comment_at REAL,
    first_seen_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'novo',
    has_trigger INTEGER NOT NULL DEFAULT 0,
    keyword TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    replied_at REAL,
    after_frontier INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comment_inbox_state
    ON comment_inbox (state, has_trigger, first_seen_at);
-- Fila persistente de reenvio seguro (2026-12-29): só falha CERTA
-- de não envio (502/503 antes de confirmar bolha, 404 sem digitar)
-- entra aqui, com o mesmo client_id (TikSocket deduplica). Timeout/
-- incerto NUNCA entra: repetir poderia duplicar para a pessoa.
CREATE TABLE IF NOT EXISTS outbound_retry_queue (
    client_id TEXT PRIMARY KEY,
    display_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    chat_id TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at REAL NOT NULL,
    last_error TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outbound_retry_due
    ON outbound_retry_queue (state, next_retry_at);
"""

# Tabelas do alicerce multi-conta/multi-conexão (API + painel).
_SCHEMA_MULTI = """
CREATE TABLE IF NOT EXISTS tiktok_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    session_name TEXT NOT NULL UNIQUE DEFAULT 'default',
    status TEXT NOT NULL DEFAULT 'disconnected',
    proxy_url TEXT NOT NULL DEFAULT '',
    last_connected_at TEXT,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chatwoot_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tiktok_account_id INTEGER NOT NULL REFERENCES tiktok_accounts(id),
    name TEXT NOT NULL DEFAULT '',
    base_url TEXT NOT NULL DEFAULT '',
    inbox_identifier TEXT NOT NULL DEFAULT '',
    inbox_name TEXT NOT NULL DEFAULT '',
    webhook_url TEXT NOT NULL DEFAULT '',
    secret_encrypted TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    key_hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL DEFAULT '',
    last_used_at TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS webhook_endpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id INTEGER REFERENCES chatwoot_connections(id),
    url TEXT NOT NULL,
    secret_encrypted TEXT,
    events TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER REFERENCES tiktok_accounts(id),
    connection_id INTEGER REFERENCES chatwoot_connections(id),
    type TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_status_retry
    ON events (status, next_retry_at);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

# Tabelas antigas que ganham account_id/connection_id. As chaves
# primárias atuais ficam como estão neste PR (o fluxo single-account
# não muda); trocar para chave composta por conta é PR futuro, quando
# os workers multi-conta entrarem.
_TABLES_WITH_ACCOUNT = (
    "delivered",
    "conversations",
    "comment_conversations",
    "display_map",
)


class Store:
    def __init__(self, path, account_session="default", chatwoot_url="",
                 master_key=""):
        self._lock = threading.RLock()
        self._master_key = master_key or ""
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.executescript(_SCHEMA_MULTI)
            self._add_account_columns()
            self._add_comment_inbox_columns()
            self.default_account_id = self._ensure_default_account(
                account_session or "default")
            self.default_connection_id = self._ensure_default_connection(
                chatwoot_url or "")
            self._backfill_account_columns()
            self._conn.execute("PRAGMA user_version=1")
            self._conn.commit()

    # -- migração multi-conta -------------------------------------------

    def _columns(self, table):
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {row[1] for row in rows}

    def _add_account_columns(self):
        for table in _TABLES_WITH_ACCOUNT:
            columns = self._columns(table)
            if "account_id" not in columns:
                self._conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN account_id INTEGER"
                    " REFERENCES tiktok_accounts(id)")
            if "connection_id" not in columns:
                self._conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN connection_id INTEGER"
                    " REFERENCES chatwoot_connections(id)")

    def _add_comment_inbox_columns(self):
        columns = self._columns("comment_inbox")
        for column in ("avatar_url", "comment_url", "liked_source"):
            if column not in columns:
                self._conn.execute(
                    f"ALTER TABLE comment_inbox ADD COLUMN {column}"
                    " TEXT NOT NULL DEFAULT ''")
        # liked NULL = fonte não informou; nunca inventar estado.
        for column in ("liked", "liked_at"):
            if column not in columns:
                kind = "INTEGER" if column == "liked" else "REAL"
                self._conn.execute(
                    f"ALTER TABLE comment_inbox ADD COLUMN {column} {kind}")

    def _ensure_default_account(self, session_name):
        row = self._conn.execute(
            "SELECT id FROM tiktok_accounts WHERE session_name = ?",
            (session_name,),
        ).fetchone()
        if row:
            return row[0]
        now = _now()
        cursor = self._conn.execute(
            "INSERT INTO tiktok_accounts"
            " (name, session_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("default", session_name, now, now),
        )
        return cursor.lastrowid

    def _ensure_default_connection(self, chatwoot_url):
        """Conexão padrão a partir do registro atual da caixa (state)."""
        row = self._conn.execute(
            "SELECT id FROM chatwoot_connections"
            " WHERE tiktok_account_id = ? ORDER BY id LIMIT 1",
            (self.default_account_id,),
        ).fetchone()
        registered = self.registered_inbox() or {}
        secret_encrypted = None
        if registered.get("secret") and self._master_key:
            secret_encrypted = encrypt_secret(
                self._master_key, registered["secret"])
        now = _now()
        if row:
            # Espelha o registro atual sem apagar o que já foi gravado:
            # campo vazio no registro não sobrescreve a conexão.
            self._conn.execute(
                "UPDATE chatwoot_connections SET"
                " base_url = CASE WHEN ? != '' THEN ? ELSE base_url END,"
                " inbox_identifier = CASE WHEN ? != '' THEN ?"
                "   ELSE inbox_identifier END,"
                " inbox_name = CASE WHEN ? != '' THEN ? ELSE inbox_name END,"
                " webhook_url = CASE WHEN ? != '' THEN ? ELSE webhook_url END,"
                " secret_encrypted = COALESCE(?, secret_encrypted),"
                " updated_at = ? WHERE id = ?",
                (chatwoot_url, chatwoot_url,
                 registered.get("identifier", ""),
                 registered.get("identifier", ""),
                 registered.get("inbox_name", ""),
                 registered.get("inbox_name", ""),
                 registered.get("webhook_url", ""),
                 registered.get("webhook_url", ""),
                 secret_encrypted, now, row[0]),
            )
            return row[0]
        cursor = self._conn.execute(
            "INSERT INTO chatwoot_connections"
            " (tiktok_account_id, name, base_url, inbox_identifier,"
            "  inbox_name, webhook_url, secret_encrypted,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.default_account_id, "default", chatwoot_url,
             registered.get("identifier", ""), registered.get("inbox_name", ""),
             registered.get("webhook_url", ""), secret_encrypted, now, now),
        )
        connection_id = cursor.lastrowid
        self._conn.execute(
            "INSERT INTO audit_logs (actor, action, entity_type, entity_id,"
            " details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("system", "migration.multi_account", "chatwoot_connection",
             str(connection_id),
             "conta/conexao padrao criadas a partir do registro atual",
             now),
        )
        return connection_id

    def _backfill_account_columns(self):
        for table in _TABLES_WITH_ACCOUNT:
            self._conn.execute(
                f"UPDATE {table} SET account_id = ? WHERE account_id IS NULL",
                (self.default_account_id,))
            self._conn.execute(
                f"UPDATE {table} SET connection_id = ?"
                " WHERE connection_id IS NULL",
                (self.default_connection_id,))

    # -- fluxo atual ------------------------------------------------------

    def was_delivered(self, kind, tiktok_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM delivered WHERE kind = ? AND tiktok_id = ?",
                (kind, str(tiktok_id)),
            ).fetchone()
            return row is not None

    def mark_delivered(self, kind, tiktok_id, chatwoot_message_id=None,
                       account_id=None, connection_id=None):
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO delivered (kind, tiktok_id,"
                " chatwoot_message_id, created_at, account_id, connection_id)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (kind, str(tiktok_id), chatwoot_message_id, _now(),
                 account_id or self.default_account_id,
                 connection_id or self.default_connection_id),
            )
            if chatwoot_message_id is not None:
                self._conn.execute(
                    "UPDATE delivered SET chatwoot_message_id = ?"
                    " WHERE kind = ? AND tiktok_id = ?"
                    " AND chatwoot_message_id IS NULL",
                    (chatwoot_message_id, kind, str(tiktok_id)))
            self._conn.commit()

    def claim_delivered(self, kind, check_ids, alias_ids=()):
        """Reserva atômica anti-replay.

        Se qualquer check_id já existe, é duplicata: grava os aliases
        que faltam (para o próximo replay também cair) e devolve
        False. Se nenhum existe, reserva todos de uma vez e devolve
        True — dois fluxos concorrentes (SSE + resync) não entregam
        a mesma DM duas vezes. Falha na entrega chama
        release_delivered para poder tentar de novo.
        """
        check = [str(x) for x in check_ids if str(x or "")]
        aliases = [str(x) for x in alias_ids if str(x or "")]
        if not check:
            return False
        with self._lock:
            marks = ",".join("?" for _ in check)
            row = self._conn.execute(
                f"SELECT 1 FROM delivered WHERE kind = ?"
                f" AND tiktok_id IN ({marks}) LIMIT 1",
                (kind, *check)).fetchone()
            for tiktok_id in dict.fromkeys(check + aliases):
                self._conn.execute(
                    "INSERT OR IGNORE INTO delivered (kind, tiktok_id,"
                    " chatwoot_message_id, created_at, account_id,"
                    " connection_id) VALUES (?, ?, NULL, ?, ?, ?)",
                    (kind, tiktok_id, _now(), self.default_account_id,
                     self.default_connection_id))
            self._conn.commit()
            return row is None

    def mark_history_baseline(self, kind, tiktok_ids):
        """Registra histórico para sempre, sem entregar.

        chatwoot_message_id = 0 marca registro permanente: nem
        release_delivered (que só apaga placeholder NULL de entrega
        falha) consegue remover. É o banquinho de IDs aprovado:
        mensagem antiga conhecida nunca reaparece, mesmo anos depois
        ou com id instável (fingerprint entra junto nos aliases).
        """
        ids = [str(x) for x in tiktok_ids if str(x or "")]
        if not ids:
            return
        with self._lock:
            for tiktok_id in dict.fromkeys(ids):
                self._conn.execute(
                    "INSERT OR IGNORE INTO delivered (kind, tiktok_id,"
                    " chatwoot_message_id, created_at, account_id,"
                    " connection_id) VALUES (?, ?, 0, ?, ?, ?)",
                    (kind, tiktok_id, _now(), self.default_account_id,
                     self.default_connection_id))
                self._conn.execute(
                    "UPDATE delivered SET chatwoot_message_id = 0"
                    " WHERE kind = ? AND tiktok_id = ?"
                    " AND chatwoot_message_id IS NULL",
                    (kind, tiktok_id))
            self._conn.commit()

    def release_delivered(self, kind, tiktok_ids):
        """Desfaz a reserva (só placeholders sem confirmação)."""
        ids = [str(x) for x in tiktok_ids if str(x or "")]
        if not ids:
            return
        with self._lock:
            marks = ",".join("?" for _ in ids)
            self._conn.execute(
                f"DELETE FROM delivered WHERE kind = ?"
                f" AND chatwoot_message_id IS NULL"
                f" AND tiktok_id IN ({marks})",
                (kind, *ids))
            self._conn.commit()

    def confirm_delivered(self, kind, tiktok_ids, chatwoot_message_id):
        # Entregue é para sempre: sem id do Chatwoot na resposta, 0
        # marca permanente (NULL seria placeholder apagável).
        if chatwoot_message_id is None:
            chatwoot_message_id = 0
        ids = [str(x) for x in tiktok_ids if str(x or "")]
        with self._lock:
            for tiktok_id in ids:
                self._conn.execute(
                    "INSERT OR IGNORE INTO delivered (kind, tiktok_id,"
                    " chatwoot_message_id, created_at, account_id,"
                    " connection_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (kind, tiktok_id, chatwoot_message_id, _now(),
                     self.default_account_id, self.default_connection_id))
                if chatwoot_message_id is not None:
                    self._conn.execute(
                        "UPDATE delivered SET chatwoot_message_id = ?"
                        " WHERE kind = ? AND tiktok_id = ?"
                        " AND (chatwoot_message_id IS NULL"
                        " OR chatwoot_message_id = 0)",
                        (chatwoot_message_id, kind, tiktok_id))
            self._conn.commit()

    # -- visto (read) das saídas entregues, fase 1 ----------------------
    # A saída entregue fica aguardando aqui (atravessa reinício no
    # volume) até a pessoa responder na conversa: aí a ponte manda
    # PATCH read uma vez e marca read_at, sem repetir. Sem resposta,
    # expira em ~7 dias e sai da fila — sem inventar visto e sem
    # tocar na tabela delivered (IDs para sempre).

    OUTBOUND_READ_TTL_SECONDS = 7 * 24 * 3600

    def save_outbound_read_pending(self, chat_id, display_id, message_id,
                                   source_id="", tiktok_id="",
                                   client_id="", now=None,
                                   ttl_seconds=None):
        if not display_id or not isinstance(message_id, int):
            return False
        now = time.time() if now is None else float(now)
        ttl = (self.OUTBOUND_READ_TTL_SECONDS if ttl_seconds is None
               else float(ttl_seconds))
        with self._lock:
            self._prune_outbound_read_pending(now)
            self._conn.execute(
                "INSERT OR IGNORE INTO outbound_read_pending"
                " (display_id, message_id, chat_id, source_id, tiktok_id,"
                "  client_id, delivered_at, expires_at, read_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (display_id, message_id, str(chat_id or ""),
                 str(source_id or ""), str(tiktok_id or ""),
                 str(client_id or ""), now, now + ttl))
            # Eco/retorno podem confirmar duas vezes: completa o que
            # faltava, mas nunca ressuscita quem já virou visto.
            self._conn.execute(
                "UPDATE outbound_read_pending SET"
                " chat_id = CASE WHEN chat_id = '' THEN ? ELSE chat_id END,"
                " source_id = CASE WHEN source_id = '' THEN ?"
                "   ELSE source_id END,"
                " tiktok_id = CASE WHEN tiktok_id = '' THEN ?"
                "   ELSE tiktok_id END,"
                " client_id = CASE WHEN client_id = '' THEN ?"
                "   ELSE client_id END"
                " WHERE display_id = ? AND message_id = ?"
                " AND read_at IS NULL",
                (str(chat_id or ""), str(source_id or ""),
                 str(tiktok_id or ""), str(client_id or ""),
                 display_id, message_id))
            self._conn.commit()
            return True

    def _prune_outbound_read_pending(self, now):
        # Só esta fila expira; delivered/IDs nunca são apagados aqui.
        self._conn.execute(
            "DELETE FROM outbound_read_pending WHERE expires_at <= ?",
            (float(now),))

    def pending_outbound_reads(self, chat_id="", display_id=None,
                               before=None, now=None):
        """Saídas aguardando visto desta conversa, da mais antiga p/ nova.

        Casa por display_id (conversa do ATTO) ou chat_id (TikTok):
        o id do chat pode ter sido resolvido/trocado no envio.
        `before` limita às entregues antes daquele instante (a
        resposta dela só prova visto do que já tinha saído).
        """
        now = time.time() if now is None else float(now)
        with self._lock:
            self._prune_outbound_read_pending(now)
            self._conn.commit()
            rows = self._conn.execute(
                "SELECT display_id, message_id, chat_id, source_id,"
                " tiktok_id, client_id, delivered_at, expires_at"
                " FROM outbound_read_pending"
                " WHERE read_at IS NULL"
                " AND ((? IS NOT NULL AND display_id = ?)"
                "      OR (? != '' AND chat_id = ?))"
                " AND (? IS NULL OR delivered_at < ?)"
                " ORDER BY delivered_at, message_id",
                (display_id, display_id, str(chat_id or ""),
                 str(chat_id or ""), before, before)).fetchall()
        keys = ("display_id", "message_id", "chat_id", "source_id",
                "tiktok_id", "client_id", "delivered_at", "expires_at")
        return [dict(zip(keys, row)) for row in rows]

    def pending_outbound_read_chats(self, limit=20, now=None):
        """Conversas (chat_id TikTok) com saída aguardando visto.

        Da aguardando há mais tempo para a mais nova; a vigia do
        visto silencioso confere poucas por rodada.
        """
        now = time.time() if now is None else float(now)
        with self._lock:
            self._prune_outbound_read_pending(now)
            self._conn.commit()
            rows = self._conn.execute(
                "SELECT chat_id, MIN(delivered_at) AS oldest"
                " FROM outbound_read_pending"
                " WHERE read_at IS NULL AND chat_id != ''"
                " GROUP BY chat_id ORDER BY oldest LIMIT ?",
                (max(1, int(limit)),)).fetchall()
        return [row[0] for row in rows]

    def mark_outbound_read(self, display_id, message_id, now=None):
        now = time.time() if now is None else float(now)
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE outbound_read_pending SET read_at = ?"
                " WHERE display_id = ? AND message_id = ?"
                " AND read_at IS NULL",
                (now, display_id, message_id))
            self._conn.commit()
            return cursor.rowcount > 0

    def discard_outbound_read_pending(self, display_id, message_id):
        """Saída que virou falha não aguarda visto."""
        with self._lock:
            self._conn.execute(
                "DELETE FROM outbound_read_pending"
                " WHERE display_id = ? AND message_id = ?"
                " AND read_at IS NULL",
                (display_id, message_id))
            self._conn.commit()

    def get_dm_frontier(self, chat_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT frontier_at FROM dm_frontiers WHERE chat_id = ?",
                (str(chat_id),)).fetchone()
            return row[0] if row else None

    def set_dm_frontier(self, chat_id, frontier_at):
        if not chat_id or not frontier_at:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO dm_frontiers (chat_id, frontier_at, updated_at)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(chat_id) DO UPDATE SET"
                " frontier_at = MAX(frontier_at, excluded.frontier_at),"
                " updated_at = excluded.updated_at",
                (str(chat_id), float(frontier_at), _now()))
            self._conn.commit()

    def claim_outbound_webhook(self, message_id):
        """True só na primeira vez; replay do mesmo webhook é False."""
        if not isinstance(message_id, int):
            return True
        with self._lock:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO outbound_webhooks"
                " (message_id, created_at) VALUES (?, ?)",
                (message_id, _now()))
            self._conn.commit()
            return cursor.rowcount > 0

    # -- fila de reenvio seguro ----------------------------------------

    _RETRY_KEYS = ("client_id", "display_id", "message_id", "chat_id",
                   "content", "attempts", "next_retry_at", "last_error",
                   "state", "created_at", "updated_at")

    def enqueue_send_retry(self, client_id, display_id, message_id,
                           chat_id, content, error="", delay=60.0,
                           now=None):
        """Enfileira (ou atualiza) reenvio; client_id é a chave.

        Mesmo client_id nunca vira duas filas: é a idempotência que
        o TikSocket usa para não digitar duas vezes.
        """
        if not client_id or not isinstance(message_id, int):
            return False
        now = time.time() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                "INSERT INTO outbound_retry_queue"
                " (client_id, display_id, message_id, chat_id, content,"
                "  attempts, next_retry_at, last_error, state,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 0, ?, ?, 'pending', ?, ?)"
                " ON CONFLICT(client_id) DO UPDATE SET"
                "  chat_id = excluded.chat_id,"
                "  content = excluded.content,"
                "  next_retry_at = excluded.next_retry_at,"
                "  last_error = excluded.last_error,"
                "  state = 'pending', updated_at = excluded.updated_at",
                (str(client_id), display_id, message_id,
                 str(chat_id or ""), str(content or ""),
                 now + float(delay), str(error or ""), now, now))
            self._conn.commit()
            return True

    def due_send_retries(self, now=None, limit=5):
        now = time.time() if now is None else float(now)
        with self._lock:
            rows = self._conn.execute(
                "SELECT client_id, display_id, message_id, chat_id,"
                " content, attempts, next_retry_at, last_error, state,"
                " created_at, updated_at FROM outbound_retry_queue"
                " WHERE state = 'pending' AND next_retry_at <= ?"
                " ORDER BY next_retry_at LIMIT ?",
                (now, max(1, int(limit)))).fetchall()
        return [dict(zip(self._RETRY_KEYS, row)) for row in rows]

    def get_send_retry(self, client_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT client_id, display_id, message_id, chat_id,"
                " content, attempts, next_retry_at, last_error, state,"
                " created_at, updated_at FROM outbound_retry_queue"
                " WHERE client_id = ?", (str(client_id),)).fetchone()
        return dict(zip(self._RETRY_KEYS, row)) if row else None

    def update_send_retry(self, client_id, attempts, next_retry_at,
                          error="", state="pending", chat_id=None,
                          now=None):
        now = time.time() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                "UPDATE outbound_retry_queue SET attempts = ?,"
                " next_retry_at = ?, last_error = ?, state = ?,"
                " chat_id = CASE WHEN ? IS NULL THEN chat_id ELSE ? END,"
                " updated_at = ? WHERE client_id = ?",
                (int(attempts), float(next_retry_at), str(error or ""),
                 state, chat_id, chat_id, now, str(client_id)))
            self._conn.commit()

    def finish_send_retry(self, client_id):
        with self._lock:
            self._conn.execute(
                "DELETE FROM outbound_retry_queue WHERE client_id = ?",
                (str(client_id),))
            self._conn.commit()

    # -- caixa de comentários (aba sempre viva + backlog) ---------------

    _COMMENT_KEYS = (
        "comment_id", "post_id", "post_url", "caption", "author",
        "nickname", "avatar_url", "comment_url", "liked", "liked_at",
        "liked_source", "text",
        "comment_at", "first_seen_at",
        "last_seen_at", "state", "has_trigger", "keyword", "reason",
        "error", "replied_at", "after_frontier")

    def get_comment_inbox(self, comment_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT comment_id, post_id, post_url, caption, author,"
                " nickname, avatar_url, comment_url, liked, liked_at, liked_source, text,"
                " comment_at, first_seen_at,"
                " last_seen_at, state, has_trigger, keyword, reason,"
                " error, replied_at, after_frontier FROM comment_inbox"
                " WHERE comment_id = ?", (str(comment_id),)).fetchone()
        return dict(zip(self._COMMENT_KEYS, row)) if row else None

    def upsert_comment_inbox(self, record):
        """Grava/atualiza comentário visto sem ressuscitar terminal.

        Quem já está respondido/antigo/ignorado continua assim numa
        releitura (só last_seen e dados de exibição atualizam); os
        demais estados podem evoluir conforme a classificação nova.
        Devolve (registro, criado_agora).
        """
        now = float(record.get("first_seen_at") or time.time())
        with self._lock:
            existing = self.get_comment_inbox(record["comment_id"])
            if existing is None:
                self._conn.execute(
                    "INSERT INTO comment_inbox (comment_id, post_id,"
                    " post_url, caption, author, nickname, avatar_url,"
                    " comment_url, liked, liked_at, liked_source, text,"
                    " comment_at, first_seen_at, last_seen_at, state,"
                    " has_trigger, keyword, reason, error, replied_at,"
                    " after_frontier, updated_at) VALUES"
                    " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (str(record["comment_id"]),
                     str(record.get("post_id") or ""),
                     str(record.get("post_url") or ""),
                     str(record.get("caption") or ""),
                     str(record.get("author") or ""),
                     str(record.get("nickname") or ""),
                     str(record.get("avatar_url") or ""),
                     str(record.get("comment_url") or ""),
                     (None if record.get("liked") is None
                      else (1 if record.get("liked") else 0)),
                     record.get("liked_at"),
                     str(record.get("liked_source") or ""),
                     str(record.get("text") or ""),
                     record.get("comment_at"), now,
                     float(record.get("last_seen_at") or now),
                     str(record.get("state") or "novo"),
                     1 if record.get("has_trigger") else 0,
                     str(record.get("keyword") or ""),
                     str(record.get("reason") or ""),
                     str(record.get("error") or ""),
                     record.get("replied_at"),
                     1 if record.get("after_frontier") else 0, _now()))
                self._conn.commit()
                return self.get_comment_inbox(record["comment_id"]), True
            terminal = existing["state"] in (
                "respondido", "antigo", "ignorado")
            state = existing["state"] if terminal else str(
                record.get("state") or existing["state"])
            self._conn.execute(
                "UPDATE comment_inbox SET"
                " post_id = CASE WHEN ? != '' THEN ? ELSE post_id END,"
                " post_url = CASE WHEN ? != '' THEN ? ELSE post_url END,"
                " caption = CASE WHEN ? != '' THEN ? ELSE caption END,"
                " author = CASE WHEN ? != '' THEN ? ELSE author END,"
                " nickname = CASE WHEN ? != '' THEN ? ELSE nickname END,"
                " avatar_url = CASE WHEN ? != '' THEN ? ELSE avatar_url END,"
                " comment_url = CASE WHEN ? != '' THEN ? ELSE comment_url END,"
                " liked = CASE WHEN liked = 1 THEN 1"
                " WHEN ? IS NOT NULL THEN ? ELSE liked END,"
                " liked_source = CASE WHEN liked = 1 THEN liked_source"
                " WHEN ? != '' THEN ? ELSE liked_source END,"
                " text = CASE WHEN ? != '' THEN ? ELSE text END,"
                " comment_at = COALESCE(comment_at, ?),"
                " last_seen_at = ?, state = ?,"
                " has_trigger = ?, keyword = ?,"
                " reason = CASE WHEN ? THEN reason ELSE ? END,"
                " error = CASE WHEN ? THEN error ELSE ? END,"
                " after_frontier = MAX(after_frontier, ?),"
                " updated_at = ? WHERE comment_id = ?",
                (str(record.get("post_id") or ""),
                 str(record.get("post_id") or ""),
                 str(record.get("post_url") or ""),
                 str(record.get("post_url") or ""),
                 str(record.get("caption") or ""),
                 str(record.get("caption") or ""),
                 str(record.get("author") or ""),
                 str(record.get("author") or ""),
                 str(record.get("nickname") or ""),
                 str(record.get("nickname") or ""),
                 str(record.get("avatar_url") or ""),
                 str(record.get("avatar_url") or ""),
                 str(record.get("comment_url") or ""),
                 str(record.get("comment_url") or ""),
                 (None if record.get("liked") is None
                  else (1 if record.get("liked") else 0)),
                 (None if record.get("liked") is None
                  else (1 if record.get("liked") else 0)),
                 str(record.get("liked_source") or ""),
                 str(record.get("liked_source") or ""),
                 str(record.get("text") or ""),
                 str(record.get("text") or ""),
                 record.get("comment_at"),
                 float(record.get("last_seen_at") or now), state,
                 1 if record.get("has_trigger") else 0,
                 str(record.get("keyword") or ""),
                 1 if terminal else 0, str(record.get("reason") or ""),
                 1 if terminal else 0, str(record.get("error") or ""),
                 1 if record.get("after_frontier") else 0, _now(),
                 str(record["comment_id"])))
            self._conn.commit()
            return self.get_comment_inbox(record["comment_id"]), False

    def set_comment_state(self, comment_id, state, reason="",
                          error="", replied_at=None):
        with self._lock:
            self._conn.execute(
                "UPDATE comment_inbox SET state = ?, reason = ?,"
                " error = ?, replied_at = COALESCE(?, replied_at),"
                " updated_at = ? WHERE comment_id = ?",
                (str(state), str(reason or ""), str(error or ""),
                 replied_at, _now(), str(comment_id)))
            self._conn.commit()
        return self.get_comment_inbox(comment_id)

    def comment_inbox_list(self, filtro="todos", limit=200,
                           period_days=None, now=None):
        """Lista filtrada, recentes primeiro (hora original/chegada)."""
        now = time.time() if now is None else float(now)
        where, args = "", []
        if filtro == "novos":
            where = (" WHERE state IN ('novo', 'aguardando', 'falha')"
                     " AND after_frontier = 1")
        elif filtro == "aguardando":
            where = (" WHERE state IN ('aguardando', 'falha')"
                     " AND has_trigger = 1")
            if period_days is not None:
                if float(period_days) <= 0:
                    where += " AND after_frontier = 1"
                else:
                    where += (" AND COALESCE(comment_at, first_seen_at)"
                              " >= ?")
                    args.append(now - float(period_days) * 86400)
        elif filtro == "gatilho":
            where = (" WHERE has_trigger = 1"
                     " AND state NOT IN ('antigo', 'ignorado')")
        elif filtro == "respondidos":
            where = " WHERE state = 'respondido'"
        elif filtro == "antigos":
            where = " WHERE state = 'antigo'"
        elif filtro == "sem_gatilho":
            where = (" WHERE state IN ('sem_gatilho', 'ignorado')"
                     " OR (has_trigger = 0 AND state = 'novo')")
        with self._lock:
            rows = self._conn.execute(
                "SELECT comment_id, post_id, post_url, caption, author,"
                " nickname, avatar_url, comment_url, liked, liked_at, liked_source, text,"
                " comment_at, first_seen_at,"
                " last_seen_at, state, has_trigger, keyword, reason,"
                " error, replied_at, after_frontier FROM comment_inbox"
                + where
                + " ORDER BY COALESCE(comment_at, first_seen_at) DESC,"
                  " first_seen_at DESC LIMIT ?",
                (*args, max(1, min(int(limit), 1000)))).fetchall()
        return [dict(zip(self._COMMENT_KEYS, row)) for row in rows]

    def comment_inbox_counts(self, period_days=None, now=None):
        counts = {}
        for filtro in ("todos", "novos", "aguardando", "gatilho",
                       "respondidos", "antigos", "sem_gatilho"):
            counts[filtro] = len(self.comment_inbox_list(
                filtro, limit=1000, period_days=period_days, now=now))
        return counts

    def comment_backlog(self, limit=10, period_days=None, now=None,
                        oldest_first=True):
        rows = self.comment_inbox_list(
            "aguardando", limit=1000, period_days=period_days, now=now)
        rows.sort(key=lambda r: (
            r.get("comment_at") or r.get("first_seen_at") or 0))
        if not oldest_first:
            rows.reverse()
        return rows[:max(1, int(limit))]

    def dismiss_comment_backlog(self, period_days=None, now=None):
        """“Só daqui para frente”: aguardando vira ignorado registrado."""
        rows = self.comment_inbox_list(
            "aguardando", limit=1000, period_days=None, now=now)
        for row in rows:
            self.set_comment_state(
                row["comment_id"], "ignorado",
                reason="deixado para trás: só daqui para frente")
        return len(rows)

    def get_conversation(self, tiktok_chat_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT display_id FROM conversations WHERE tiktok_chat_id = ?",
                (str(tiktok_chat_id),),
            ).fetchone()
            return row[0] if row else None

    def save_conversation(self, tiktok_chat_id, source_id, display_id,
                          account_id=None, connection_id=None):
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO conversations (tiktok_chat_id,"
                " source_id, display_id, updated_at, account_id,"
                " connection_id) VALUES (?, ?, ?, ?, ?, ?)",
                (str(tiktok_chat_id), source_id, display_id, _now(),
                 account_id or self.default_account_id,
                 connection_id or self.default_connection_id),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO display_map (display_id, source_id,"
                " account_id, connection_id) VALUES (?, ?, ?, ?)",
                (display_id, source_id,
                 account_id or self.default_account_id,
                 connection_id or self.default_connection_id),
            )
            self._conn.commit()

    def get_comment_conversation(self, tiktok_comment_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT display_id FROM comment_conversations"
                " WHERE tiktok_comment_id = ?",
                (str(tiktok_comment_id),),
            ).fetchone()
            return row[0] if row else None

    def save_comment_conversation(self, tiktok_comment_id, display_id, post_id,
                                  account_id=None, connection_id=None):
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO comment_conversations"
                " (tiktok_comment_id, display_id, post_id, created_at,"
                "  account_id, connection_id) VALUES (?, ?, ?, ?, ?, ?)",
                (str(tiktok_comment_id), display_id, str(post_id), _now(),
                 account_id or self.default_account_id,
                 connection_id or self.default_connection_id),
            )
            self._conn.commit()

    def save_ai_api_key(self, api_key):
        """Guarda a chave da IA sem nunca devolver para a tela.

        Com BRIDGE_MASTER_KEY, grava criptografada; sem ela, fica
        só no banquinho interno do volume (nunca em log/tela).
        """
        value = str(api_key or "").strip()
        if not value:
            self.set_state("comment_ai_api_key", "")
            return
        if self._master_key:
            value = encrypt_secret(self._master_key, value)
        self.set_state("comment_ai_api_key", value)

    def get_ai_api_key(self):
        value = self.get_state("comment_ai_api_key") or ""
        if value.startswith("v1:"):
            if not self._master_key:
                return ""
            try:
                return decrypt_secret(self._master_key, value)
            except Exception:
                return ""
        return value

    def mark_comment_liked(self, comment_id, source="manual"):
        with self._lock:
            self._conn.execute(
                "UPDATE comment_inbox SET liked=1, liked_at=?, "
                "liked_source=? WHERE comment_id=?",
                (time.time(), str(source or "manual"), str(comment_id)))
            self._conn.commit()
        return self.get_comment_inbox(comment_id)

    def get_comment_by_display(self, display_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT tiktok_comment_id, post_id"
                " FROM comment_conversations WHERE display_id = ?"
                " ORDER BY created_at DESC LIMIT 1",
                (display_id,),
            ).fetchone()
            if not row:
                return None
            return {"comment_id": row[0], "post_id": row[1]}

    def get_chat_by_display(self, display_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT tiktok_chat_id FROM conversations"
                " WHERE display_id = ? ORDER BY updated_at DESC LIMIT 1",
                (display_id,),
            ).fetchone()
            return row[0] if row else None

    def get_source_by_display(self, display_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT source_id FROM display_map WHERE display_id = ?",
                (display_id,),
            ).fetchone()
            return row[0] if row else None

    def save_display_map(self, display_id, source_id,
                         account_id=None, connection_id=None):
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO display_map (display_id, source_id,"
                " account_id, connection_id) VALUES (?, ?, ?, ?)",
                (display_id, source_id,
                 account_id or self.default_account_id,
                 connection_id or self.default_connection_id),
            )
            self._conn.commit()

    def get_state(self, key):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM state WHERE key = ?", (key,)
            ).fetchone()
            return row[0] if row else None

    def set_state(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                (key, str(value)),
            )
            self._conn.commit()

    # -- caixa cadastrada via endpoint ------------------------------------

    def save_registered_inbox(self, identifier, secret, webhook_url=None,
                              inbox_name=None):
        """Guarda o cadastro da caixa (endpoint POST /register-inbox).

        Uma linha só: um novo cadastro substitui o anterior. As chaves
        ficam na tabela state, como o resto do estado interno, e são
        espelhadas na conexão padrão (secret criptografado, se houver
        BRIDGE_MASTER_KEY).
        """
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                ("inbox_identifier", str(identifier)),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                ("inbox_secret", str(secret)),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                ("inbox_webhook_url", str(webhook_url or "")),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                ("inbox_name", str(inbox_name or "")),
            )
            secret_encrypted = None
            if secret and self._master_key:
                secret_encrypted = encrypt_secret(self._master_key, str(secret))
            self._conn.execute(
                "UPDATE chatwoot_connections SET inbox_identifier = ?,"
                " inbox_name = ?, webhook_url = ?,"
                " secret_encrypted = COALESCE(?, secret_encrypted),"
                " updated_at = ? WHERE id = ?",
                (str(identifier), str(inbox_name or ""),
                 str(webhook_url or ""), secret_encrypted, _now(),
                 self.default_connection_id),
            )
            self._conn.commit()

    def registered_inbox(self):
        """Devolve o cadastro da caixa como dict, ou None se não há."""
        identifier = self.get_state("inbox_identifier")
        if not identifier:
            return None
        return {
            "identifier": identifier,
            "secret": self.get_state("inbox_secret") or "",
            "webhook_url": self.get_state("inbox_webhook_url") or "",
            "inbox_name": self.get_state("inbox_name") or "",
        }

    # -- multi-contas no mesmo robô/painel ----------------------------
    # Cada conta: session_name próprio (sessão separada no TikSocket),
    # conexão/caixa própria e banquinho próprio (accounts.py). Sem
    # caixa+secret a conta nasce PREPARADA e desligada; com os dois,
    # nasce ATIVA e o gerenciador sobe o serviço dela na hora. A conta
    # padrão/atual nunca é tocada nem copiada.

    def list_accounts(self):
        """Contas separadas, padrão primeiro, sem segredo nenhum."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.id, a.name, a.username, a.session_name,"
                " a.status, a.last_connected_at, a.last_error,"
                " c.id, c.name, c.inbox_name, c.inbox_identifier, c.active"
                " FROM tiktok_accounts a"
                " LEFT JOIN chatwoot_connections c"
                "   ON c.tiktok_account_id = a.id"
                " ORDER BY (a.id = ?) DESC, a.id, c.id",
                (self.default_account_id,),
            ).fetchall()
        accounts = {}
        for row in rows:
            account = accounts.setdefault(row[0], {
                "id": row[0], "name": row[1], "username": row[2],
                "session_name": row[3], "status": row[4],
                "last_connected_at": row[5], "last_error": row[6],
                "is_default": row[0] == self.default_account_id,
                "connections": [],
            })
            if row[7] is not None:
                account["connections"].append({
                    "id": row[7], "name": row[8], "inbox_name": row[9],
                    "has_inbox": bool(row[10]), "active": bool(row[11]),
                })
        return list(accounts.values())

    def list_active_accounts(self):
        """Contas ativas além da padrão, com a caixa de cada uma.

        O secret NÃO sai daqui em texto puro: devolve só o
        secret_encrypted (se houver chave mestra); sem ela, o secret
        mora no banquinho próprio da conta (state), como o da atual.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.id, a.name, a.username, a.session_name,"
                " c.inbox_identifier, c.secret_encrypted, c.base_url"
                " FROM tiktok_accounts a"
                " JOIN chatwoot_connections c"
                "   ON c.tiktok_account_id = a.id AND c.active = 1"
                " WHERE a.status = 'active' AND a.id != ?"
                " ORDER BY a.id",
                (self.default_account_id,),
            ).fetchall()
        return [{
            "id": r[0], "name": r[1], "username": r[2],
            "session_name": r[3], "inbox_identifier": r[4] or "",
            "secret_encrypted": r[5], "base_url": r[6] or "",
            "status": "active", "is_default": False,
        } for r in rows]

    def decrypt_connection_secret(self, secret_encrypted):
        if not secret_encrypted or not self._master_key:
            return ""
        try:
            return decrypt_secret(self._master_key, secret_encrypted)
        except Exception:  # noqa: BLE001 - secret ilegível = sem secret
            return ""

    def create_active_account(self, name, username="",
                              inbox_identifier="", webhook_secret="",
                              base_url=""):
        """Cria conta ATIVA com caixa própria. Quem sobe o serviço
        dela (sessão/login/worker) é o gerenciador (accounts.py)."""
        identifier = str(inbox_identifier or "").strip()
        secret = str(webhook_secret or "").strip()
        if not identifier or not secret:
            raise ValueError(
                "para ativar a conta, cole o identificador da caixa "
                "dela no ATTO e o segredo do webhook dela")
        return self._create_account(
            name, username, status="active",
            inbox_identifier=identifier, webhook_secret=secret,
            base_url=str(base_url or "").strip())

    def create_prepared_account(self, name, username=""):
        """Cria conta separada, preparada e desligada. Não loga nada."""
        return self._create_account(name, username, status="prepared")

    def _create_account(self, name, username="", status="prepared",
                        inbox_identifier="", webhook_secret="",
                        base_url=""):
        import re
        import unicodedata
        name = " ".join(str(name or "").split())[:80]
        username = str(username or "").strip().lstrip("@")[:80]
        if not name and not username:
            raise ValueError("dê um nome ou o @ da conta nova")
        if not name:
            name = "@" + username
        base = unicodedata.normalize("NFKD", username or name)
        base = base.encode("ascii", "ignore").decode().lower()
        base = re.sub(r"[^a-z0-9]+", "-", base).strip("-") or "conta"
        with self._lock:
            session_name = base
            suffix = 2
            while self._conn.execute(
                    "SELECT 1 FROM tiktok_accounts WHERE session_name = ?",
                    (session_name,)).fetchone():
                session_name = f"{base}-{suffix}"
                suffix += 1
            now = _now()
            cursor = self._conn.execute(
                "INSERT INTO tiktok_accounts"
                " (name, username, session_name, status, created_at,"
                "  updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (name, username, session_name, status, now, now))
            account_id = cursor.lastrowid
            # Conexão própria: ativa só com caixa dela; nada da conta
            # atual é copiado. Secret nunca em texto puro aqui: com
            # chave mestra vai criptografado; sem ela, mora só no
            # banquinho próprio da conta (state), igual ao da atual.
            secret_encrypted = None
            if webhook_secret and self._master_key:
                secret_encrypted = encrypt_secret(
                    self._master_key, webhook_secret)
            self._conn.execute(
                "INSERT INTO chatwoot_connections"
                " (tiktok_account_id, name, base_url, inbox_identifier,"
                "  secret_encrypted, active, created_at, updated_at)"
                " VALUES (?, 'default', ?, ?, ?, ?, ?, ?)",
                (account_id, base_url, inbox_identifier,
                 secret_encrypted, 1 if status == "active" else 0,
                 now, now))
            self._conn.execute(
                "INSERT INTO audit_logs (actor, action, entity_type,"
                " entity_id, details, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                ("panel",
                 "account.active" if status == "active"
                 else "account.prepared",
                 "tiktok_account", str(account_id),
                 "conta ativa com caixa propria; servico dela sobe "
                 "separado" if status == "active" else
                 "conta preparada e desligada; sem login/worker", now))
            self._conn.commit()
        return {"id": account_id, "name": name, "username": username,
                "session_name": session_name, "status": status,
                "inbox_identifier": inbox_identifier,
                "is_default": False}

    def close(self):
        with self._lock:
            self._conn.close()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


# -- segredos criptografados (só stdlib) -----------------------------------
#
# Construção encrypt-then-MAC com HMAC-SHA256: HKDF deriva chaves
# separadas de cifra e de autenticação a partir da chave mestra; o
# fluxo de cifra é HMAC(contador) com nonce aleatório de 16 bytes.
# Formato gravado: "v1:" + base64url(nonce || ciphertext || tag).
# A chave mestra aceita hex de 64 caracteres (openssl rand -hex 32),
# base64 de 32 bytes, ou qualquer texto (derivado via SHA-256).


def _master_key_bytes(master_key):
    text = str(master_key).strip()
    try:
        raw = bytes.fromhex(text)
        if len(raw) == 32:
            return raw
    except ValueError:
        pass
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        if len(raw) == 32:
            return raw
    except Exception:  # noqa: BLE001 - cai para derivação por hash
        pass
    return hashlib.sha256(text.encode()).digest()


def _hkdf(master, info):
    prk = hmac.new(b"tiktok-bridge-master", master, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()


def _keystream(enc_key, nonce, length):
    blocks = []
    counter = 0
    produced = 0
    while produced < length:
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256
        ).digest()
        blocks.append(block)
        produced += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def encrypt_secret(master_key, plaintext):
    master = _master_key_bytes(master_key)
    enc_key = _hkdf(master, b"enc")
    mac_key = _hkdf(master, b"mac")
    nonce = os.urandom(16)
    data = str(plaintext).encode()
    stream = _keystream(enc_key, nonce, len(data))
    ciphertext = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return "v1:" + base64.urlsafe_b64encode(nonce + ciphertext + tag).decode()


def decrypt_secret(master_key, stored):
    if not stored or not str(stored).startswith("v1:"):
        raise ValueError("segredo em formato desconhecido")
    raw = base64.urlsafe_b64decode(str(stored)[3:])
    nonce, ciphertext, tag = raw[:16], raw[16:-32], raw[-32:]
    master = _master_key_bytes(master_key)
    mac_key = _hkdf(master, b"mac")
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("segredo adulterado ou chave mestra errada")
    enc_key = _hkdf(master, b"enc")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream)).decode()
