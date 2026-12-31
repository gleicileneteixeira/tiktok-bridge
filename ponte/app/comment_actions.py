"""Camada adaptadora de comentários/DM/curtida: robô × API oficial.

Painel, macro, filtros e banquinho falam só com esta camada.
Hoje quem trabalha é o robô local (TikSocket). Quando a API
oficial do TikTok conectar (a Gleice está tentando; pode levar
dias), troca a fonte por configuração
(``COMMENT_ACTION_SOURCE=api_official`` ou a escolha no painel)
sem refazer fluxo nenhum.

A API oficial NÃO está ligada: o adaptador dela falha visível,
nunca finge que leu/respondeu/curtiu. O que ela precisa
entregar está em docs/API-OFICIAL-COMENTARIOS.md.
"""


class CommentActionUnavailable(RuntimeError):
    """Fonte escolhida ainda não consegue executar a ação."""


class RobotCommentActions:
    """Ações pelo robô local logado (TikSocket)."""

    name = "robo"

    def __init__(self, tiktok):
        self.tiktok = tiktok

    def studio_comments(self, limit=20):
        return self.tiktok.studio_comments(limit=limit)

    def notifications(self, kind="comment", count=20):
        return self.tiktok.notifications(kind=kind, count=count)

    def reply_comment(self, post_id, comment_id, text):
        return self.tiktok.reply_comment(post_id, comment_id, text)

    def like_comment(self, post_id, comment_id):
        return self.tiktok.like_comment(post_id, comment_id)

    def start_chat(self, username, text, client_id):
        return self.tiktok.start_chat(username, text, client_id=client_id)


class OfficialApiCommentActions:
    """API oficial: estrutura pronta, conexão ainda não.

    Cada método falha visível até a API estar conectada e
    provada. Nunca devolver sucesso/vazio fingindo que fez.
    """

    name = "api_official"

    def __init__(self, config=None):
        self.config = config

    def _unavailable(self, what):
        raise CommentActionUnavailable(
            f"API oficial ainda não conectada: não consegui {what} "
            "por ela. Volte a fonte para Robô no painel ou termine "
            "a conexão da API.")

    def studio_comments(self, limit=20):
        self._unavailable("ler os comentários")

    def notifications(self, kind="comment", count=20):
        self._unavailable("ler as notificações de comentário")

    def reply_comment(self, post_id, comment_id, text):
        self._unavailable("responder o comentário")

    def like_comment(self, post_id, comment_id):
        self._unavailable("curtir o comentário")

    def start_chat(self, username, text, client_id):
        self._unavailable("chamar no DM")


def normalize_comment_action_source(value):
    value = str(value or "").strip().lower()
    if value in ("api_official", "api", "oficial"):
        return "api_official"
    return "robo"


def make_comment_actions(source, tiktok, config=None):
    if normalize_comment_action_source(source) == "api_official":
        return OfficialApiCommentActions(config)
    return RobotCommentActions(tiktok)
