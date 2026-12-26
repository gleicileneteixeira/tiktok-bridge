"""Gatilhos da mensagem automática (DM e comentários).

Tipos (nomes da tela em pt-BR, valores internos estáveis):
- todas: qualquer mensagem do contato aciona.
- contem: palavra/frase inteira em qualquer lugar ("quero um orçamento").
- igual: a mensagem é exatamente a palavra/frase.
- comeca: a mensagem começa com a palavra/frase.
- termina: a mensagem termina com a palavra/frase.
- regex: expressão regular (ex.: (?i)(oi|olá|menu)).

Palavra-chave compara sem diferenciar maiúscula/acento. Regex roda no
texto original (a pessoa escreve as flags, ex.: (?i)), com teto de
tamanho do padrão e do texto para um padrão ruim não travar a ponte.
"""

import re
import unicodedata

TRIGGER_TYPES = ("todas", "contem", "igual", "comeca", "termina", "regex")

_ALIASES = {
    "todas": "todas", "all": "todas", "qualquer": "todas",
    "contem": "contem", "contém": "contem", "contains": "contem",
    "keyword": "contem", "palavra_chave": "contem",
    "igual": "igual", "equals": "igual", "exata": "igual",
    "comeca": "comeca", "começa": "comeca", "starts": "comeca",
    "starts_with": "comeca", "inicio": "comeca",
    "termina": "termina", "ends": "termina", "ends_with": "termina",
    "fim": "termina",
    "regex": "regex", "expressao_regular": "regex",
    "expressão_regular": "regex",
}

MAX_REGEX_CHARS = 300
MAX_TEXT_CHARS = 1000


def normalize_trigger_type(raw, default="todas"):
    value = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _ALIASES.get(value, default)


def normalize_text(text):
    """Minúscula sem acento, espaços colapsados (comparação de palavra)."""
    decomposed = unicodedata.normalize("NFKD", str(text or "").lower())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(plain.split())


def validate_regex(pattern):
    """Devolve o padrão compilado ou levanta ValueError visível."""
    pattern = str(pattern or "").strip()
    if not pattern:
        raise ValueError("escreva a expressão regular (regex) do gatilho")
    if len(pattern) > MAX_REGEX_CHARS:
        raise ValueError(
            f"regex longa demais (máximo {MAX_REGEX_CHARS} caracteres)")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"regex inválida: {exc}") from exc


def _whole_phrase(haystack, needle):
    return bool(re.search(
        r"(?<!\w)" + re.escape(needle) + r"(?!\w)", haystack,
        flags=re.UNICODE))


def match_trigger(text, trigger_type, keywords=(), regex_pattern=""):
    """Rótulo do que casou (palavra/regex/'todas') ou '' se não casou."""
    kind = normalize_trigger_type(trigger_type)
    raw = str(text or "")
    if kind == "todas":
        return "todas"
    if kind == "regex":
        pattern = str(regex_pattern or "").strip()
        if not pattern:
            return ""
        try:
            compiled = validate_regex(pattern)
        except ValueError:
            return ""
        return pattern if compiled.search(raw[:MAX_TEXT_CHARS]) else ""
    haystack = normalize_text(raw)
    # Pontuação nas bordas não impede igual/começa/termina ("menu!").
    trimmed = haystack.strip(" \t.!?,;:…\"'()[]{}")
    for keyword in keywords or []:
        needle = normalize_text(keyword).strip(" \t.!?,;:…\"'()[]{}")
        if not needle:
            continue
        if kind == "contem" and _whole_phrase(haystack, needle):
            return keyword
        if kind == "igual" and trimmed == needle:
            return keyword
        if kind == "comeca" and (
                trimmed == needle
                or trimmed.startswith(needle + " ")
                or trimmed.startswith(needle + ",")):
            return keyword
        if kind == "termina" and (
                trimmed == needle
                or trimmed.endswith(" " + needle)
                or trimmed.endswith("," + needle)):
            return keyword
    return ""


def parse_ignore_list(raw):
    """IDs/@ ignorados: um por linha ou separados por vírgula/;/|."""
    text = str(raw or "").replace("\\n", "\n")
    parts = []
    for chunk in (text.replace(";", "\n").replace(",", "\n")
                  .replace("|", "\n").splitlines()):
        chunk = chunk.strip().lstrip("@").strip().lower()
        if chunk and chunk not in parts:
            parts.append(chunk)
    return parts


def is_ignored(identifiers, ignore_list):
    """Casa id da conversa/comentário ou @ da pessoa (sem @, minúscula)."""
    ignored = {str(x or "").strip().lstrip("@").lower()
               for x in (ignore_list or []) if str(x or "").strip()}
    if not ignored:
        return False
    for value in identifiers or ():
        candidate = str(value or "").strip().lstrip("@").lower()
        if candidate and candidate in ignored:
            return True
    return False
