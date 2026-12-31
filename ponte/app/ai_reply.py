"""Sugestão de resposta com IA (OpenAI-compatível), só rascunho.

A IA nunca envia: devolve texto para ela ver, editar e aprovar.
Provedores com API compatível com chat/completions: OpenRouter,
Groq, OpenAI ou outro compatível com endereço próprio. A chave
nunca vai para log nem para a tela.
"""

import json
import urllib.error
import urllib.request

PROVIDER_BASE_URLS = {
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openai": "https://api.openai.com/v1",
}
AI_PROVIDERS = tuple(PROVIDER_BASE_URLS) + ("compativel",)


def normalize_ai_provider(raw):
    value = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "openrouter": "openrouter", "groq": "groq", "openai": "openai",
        "compativel": "compativel", "compatível": "compativel",
        "openai_compativel": "compativel",
    }
    return aliases.get(value, "openrouter")


class AiReplyError(Exception):
    pass


class AiReplyClient:
    """Cliente mínimo chat/completions; injetável nos testes."""

    def __init__(self, provider, api_key, model, base_url="",
                 timeout=30, opener=None):
        self.provider = normalize_ai_provider(provider)
        self.api_key = str(api_key or "").strip()
        self.model = str(model or "").strip()
        self.base_url = str(base_url or "").strip().rstrip("/") or \
            PROVIDER_BASE_URLS.get(self.provider, "")
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen

    def suggest(self, messages):
        if not self.api_key:
            raise AiReplyError(
                "falta a chave da IA: cole a chave em "
                "Fluxo/Automação → Responder com IA e salve")
        if not self.model:
            raise AiReplyError(
                "falta o modelo da IA: escreva o modelo em "
                "Fluxo/Automação → Responder com IA e salve")
        if not self.base_url:
            raise AiReplyError(
                "falta o endereço do provedor compatível em "
                "Fluxo/Automação → Responder com IA")
        payload = json.dumps({
            "model": self.model,
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 120,
        }).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            })
        try:
            with self._opener(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            # Nunca ecoar corpo/chave: só o código.
            raise AiReplyError(
                f"o provedor da IA recusou o pedido "
                f"(código {exc.code}); confira chave e modelo") from exc
        except Exception as exc:  # noqa: BLE001 - aviso simples
            raise AiReplyError(
                "não consegui falar com a IA agora; confira a "
                "internet/chave e tente de novo") from exc
        try:
            data = json.loads(raw or b"{}")
            text = data["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001
            raise AiReplyError(
                "a IA respondeu num formato que não entendi; "
                "tente de novo") from exc
        text = " ".join(str(text or "").split()).strip().strip('"')
        if not text:
            raise AiReplyError("a IA não sugeriu nada; tente de novo")
        return text
