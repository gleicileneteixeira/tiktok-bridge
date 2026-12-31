# API oficial do TikTok — comentários/DM/curtida

Estrutura pronta, conexão ainda não. Painel, macro, filtros e
banquinho são os mesmos; só troca a fonte em
Fluxo/Automação → Macro → **Fonte das ações de comentário**
(ou `COMMENT_ACTION_SOURCE=api_official`). Enquanto a API não
conectar e provar, escolher API oficial falha visível — nunca
finge que leu/respondeu/curtiu. Voltar para **Robô local**
restaura o caminho de hoje sem refazer fluxo.

## O que a API precisa entregar

1. **Ler comentários** recentes da conta: id real do comentário,
   id/link do vídeo, autor (@ e nome/foto se houver), texto e
   data/hora original. Sem id real, o comentário só aparece
   aguardando e nada responde sozinho.
2. **Responder comentário** pelo id, devolvendo id da resposta
   (para curtir a própria resposta e não duplicar).
3. **Curtir comentário** pelo id, idempotente (curtir de novo
   não desfaz nem duplica).
4. **Chamar no DM** pelo @/id da pessoa, com confirmação de
   entrega (id da mensagem/conversa). Perfil bloqueado/DM não
   aceito precisa voltar como erro claro para o plano B no
   comentário funcionar.
5. **Estado**: já respondido por nós e já curtido, quando a API
   souber, para não repetir.
6. **Limites/erros**: rate limit e erro de permissão claros,
   para espaçar/pausar sem derrubar DM nem o computador.

## Como ligar quando conectar

Implementar os cinco métodos de `OfficialApiCommentActions`
em `ponte/app/comment_actions.py` chamando a API, provar com
comentário real (ler → responder → curtir → DM → plano B) e só
então deixar a Gleice trocar a fonte no painel.
