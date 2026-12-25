"""Cliente da API pública do Chatwoot (canal de API, só stdlib).

Contrato conferido no clone local do Chatwoot:
- POST /public/api/v1/inboxes/{identifier}/contacts
  corpo: source_id, name, avatar_url, custom_attributes.
  Cria o contato ou reutiliza o que já tem esse source_id.
- GET  /public/api/v1/inboxes/{identifier}/contacts/{source_id}/conversations
  lista as conversas do contato (cada item tem id = display_id, status).
- POST .../contacts/{source_id}/conversations
  corpo: custom_attributes. Devolve a conversa (id = display_id).
- POST .../contacts/{source_id}/conversations/{id}/messages
  corpo: content, echo_id; com anexo vai como multipart, campo attachments[].

Não precisa de token: o identifier da caixa na URL é a credencial.
O HMAC de contato (identifier_hash) só é exigido se a caixa tiver
"hmac_mandatory" ligado — a caixa TikTok deve ser criada com ele DESLIGADO.
"""

import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
import uuid


class ChatwootError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message or ""
        super().__init__(f"Chatwoot {status}: {self.message}")


def encode_multipart(fields, files):
    """Monta um corpo multipart/form-data.

    fields: lista de (nome, valor) texto.
    files: lista de (nome_do_campo, nome_do_arquivo, content_type, bytes).
    Devolve (corpo_bytes, content_type).
    """
    boundary = "----ponte-tiktok-" + uuid.uuid4().hex
    body = bytearray()
    for name, value in fields:
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode("utf-8")
    for field_name, filename, content_type, data in files:
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        body += data + b"\r\n"
    body += f"--{boundary}--\r\n".encode("utf-8")
    return bytes(body), f"multipart/form-data; boundary={boundary}"


class ChatwootClient:
    def __init__(self, base_url, inbox_identifier):
        self.base_url = base_url.rstrip("/")
        # inbox_identifier pode ser uma string (fluxo manual / caixa API)
        # ou um callable sem argumentos (cadastro via /register-inbox, que
        # pode chegar depois da ponte subir). O identifier é resolvido a
        # cada chamada, nunca guardado em cache.
        self._identifier_source = inbox_identifier

    @property
    def identifier(self):
        source = self._identifier_source
        return source() if callable(source) else source

    def set_identifier_source(self, source):
        """Troca a fonte do identifier (string ou callable)."""
        self._identifier_source = source

    def _url(self, path):
        return f"{self.base_url}/public/api/v1/inboxes/{self.identifier}{path}"

    def _request(self, method, path, payload=None, files=None, timeout=30):
        headers = {"Accept": "application/json"}
        if files is not None:
            fields = [(key, str(value)) for key, value in (payload or {}).items()]
            body, content_type = encode_multipart(fields, files)
            headers["Content-Type"] = content_type
        elif payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        else:
            body = None
        req = urllib.request.Request(self._url(path), data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise ChatwootError(
                exc.code, exc.read().decode("utf-8", "replace")[:500]
            ) from exc

    def ensure_contact(self, source_id, name, avatar_url=None, custom_attributes=None):
        payload = {"source_id": source_id, "name": name}
        if avatar_url:
            payload["avatar_url"] = avatar_url
        if custom_attributes:
            payload["custom_attributes"] = custom_attributes
        return self._request("POST", "/contacts", payload)

    def list_conversations(self, source_id):
        quoted = urllib.parse.quote(str(source_id), safe="")
        data = self._request("GET", f"/contacts/{quoted}/conversations")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("conversations", [])
        return []

    def create_conversation(self, source_id, custom_attributes=None):
        quoted = urllib.parse.quote(str(source_id), safe="")
        payload = {}
        if custom_attributes:
            payload["custom_attributes"] = custom_attributes
        return self._request("POST", f"/contacts/{quoted}/conversations", payload)

    def ensure_conversation(self, source_id, custom_attributes=None):
        """Devolve o display_id de uma conversa aberta, ou cria uma nova."""
        try:
            for conv in self.list_conversations(source_id):
                if isinstance(conv, dict) and conv.get("status") == "open":
                    return conv.get("id")
        except ChatwootError:
            pass
        created = self.create_conversation(source_id, custom_attributes)
        if isinstance(created, dict):
            return created.get("id")
        return None

    def update_message_status(self, source_id, display_id, message_id, status,
                              external_source_id=None, external_error=None):
        """Confirma entrega/falha da bolha de saída no ATTO.

        PATCH na API pública da caixa: sem isso o ATTO espera 60 s e
        marca "A ponte não confirmou a entrega" mesmo com a DM enviada.
        """
        quoted = urllib.parse.quote(str(source_id), safe="")
        path = (f"/contacts/{quoted}/conversations/{display_id}"
                f"/messages/{message_id}")
        payload = {"status": status}
        if external_source_id:
            payload["source_id"] = str(external_source_id)
        if external_error:
            payload["external_error"] = str(external_error)
        return self._request("PATCH", path, payload)

    def create_message(self, source_id, display_id, content, echo_id, attachments=None):
        """attachments: lista de (nome_do_arquivo, content_type, bytes)."""
        quoted = urllib.parse.quote(str(source_id), safe="")
        path = f"/contacts/{quoted}/conversations/{display_id}/messages"
        payload = {"content": content, "echo_id": echo_id}
        if attachments:
            files = [
                ("attachments[]", filename, content_type, data)
                for filename, content_type, data in attachments
            ]
            return self._request("POST", path, payload, files=files)
        return self._request("POST", path, payload)


def guess_content_type(url, default="image/jpeg"):
    guessed, _ = mimetypes.guess_type(url or "")
    return guessed or default
