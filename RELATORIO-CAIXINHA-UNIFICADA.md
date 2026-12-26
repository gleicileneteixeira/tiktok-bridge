# Caixinha unificada à ponte — pacote local (sem push/deploy)

Base: branch remota `fix/status-conexao-real`, HEAD `55e29e9`, em cópia
limpa (worktree) `~/workspace/tiktok-bridge-caixinha-unificada`.
O repo sujo antigo não foi tocado.

## Correção da Gleice aplicada

**Não tirar o que já tem. Só adicionar.**

- Primeira aba **1 · Principal**: página de status do jeito antigo,
  item a item preservada; só ganhou a barra de abas no topo.
- Abas novas com visual Caixinha: **2 · DMs**, **3 · Configurações**,
  **4 · Comentários**, servidas pela própria ponte em `/caixinha`.
- Painel antigo da Caixinha (serviço separado, rotas e testes)
  preservado no código e no compose local. Nada foi excluído neste
  pacote. Desligar o serviço duplicado é passo de deploy posterior,
  só depois de provar as abas novas, com volta nomeada.

## O que foi adicionado

- `ponte/app/server.py`: rotas `/caixinha`, `/caixinha/comentarios`,
  `/caixinha/api/eventos`, `/caixinha/enviar-dm`,
  `/caixinha/api/enviar-dm`, `/caixinha/configuracoes`,
  `/caixinha/responder-comentario`; mesma autenticação da página de
  status (token na URL vira cookie HttpOnly e some da URL); barra de
  abas na Principal.
- `ponte/app/caixinha.py`: renderizador das abas novas reaproveitando
  o visual existente; cliente injetável e pop-up parametrizável sem
  mudar o comportamento antigo.
- `ponte/app/service.py`: configurações persistidas (Enter opcional,
  mensagem automática), pop-ups alimentados pela mesma escuta SSE da
  ponte (sem segundo listener/robô), envio do painel pela mesma
  fila/trava do Chatwoot, trava anti-duplicação por `client_id`,
  falha visível, mensagem automática única (uma vez por conversa, só
  DM nova ao vivo, nunca em resync de conversa antiga).
- `ponte/app/config.py` + `.env.example` + `docker-compose.local.yml`:
  `CAIXINHA_ENTER_TO_SEND` (padrão true), `AUTO_MESSAGE_ENABLED`
  (padrão false), `AUTO_MESSAGE_TEXT` (só texto, até 150 caracteres;
  erro de configuração se passar ou ligar sem texto). Comentários
  seguem desligados por padrão (só-DM); compose local corrigido de
  `true` para `false`.
- `ponte/tests/test_caixinha_unificada.py`: 6 testes novos sem rede.

## Regras conferidas

- Um robô só nas abas novas: mesmo TikSocket, mesma escuta, mesma fila.
- Sem duplicar envio: botão desabilita, `client_id` repetido é
  ignorado, automática marca antes de enviar.
- Falha visível: banner na tela e erro no pop-up, nunca sucesso falso.
- Comentários desligados: aba mostra desligado, rota responde 403 e
  nenhuma varredura de comentários/vídeos/notificações é chamada.
- Enter configurável na aba Configurações; botão Enviar sempre existe.
- Automática: uma só, só texto, até 150 caracteres, uma vez por conversa.

## Testes

- Antes: 125 testes OK.
- Depois: **131 testes OK** (`python3 -m unittest discover -s ponte/tests`),
  incluindo os testes antigos da Caixinha preservados.
- Não testado: rede real, TikTok real, render no aparelho da Gleice,
  deploy. Verde local não é prova real.

## Diff

6 arquivos alterados + 1 teste novo; 683 inserções, 18 deleções
(deleções são linhas substituídas por versão parametrizável com o
mesmo comportamento padrão, mais o padrão de comentários no compose
local). Nenhum arquivo excluído.

## Plano de deploy + desligar duplicado (só com ok dela)

1. Push único na branch `fix/status-conexao-real` (conta nova, com i),
   cartão nomeando Motor TikTok; aguardar montagem verde e conferir
   digests/commit sem sobrescrita.
2. Implantar só a imagem nova da ponte na stack `tiktok`, comentando a
   imagem atual como volta, preservando volumes/sessão. **Não desligar
   a caixinha ainda.**
3. Provar: Principal antiga igual, abas 2/3/4 abrindo, DM nova caindo,
   resposta pela aba DMs chegando à pessoa, Enter ligado/desligado,
   automática desligada por padrão.
4. Só depois da prova: escalar o serviço `caixinha` duplicado para
   0/0 (sem apagar stack/volume), conferir um robô só e DMs seguindo.
5. Volta: religar `caixinha` 1/1 e/ou voltar a imagem comentada da
   ponte; apagar imagens antigas só depois de provar a nova de pé,
   contando antes.
