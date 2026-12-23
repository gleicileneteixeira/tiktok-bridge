# Teste da branch `login-manual-tela-ao-vivo` sem tocar na produção

## Etiquetas que serão publicadas (antes de rodar)

Montagem **manual** (GitHub Actions → `build-images` → Run workflow,
escolhendo a branch `login-manual-tela-ao-vivo`) publica **somente**:

```text
ghcr.io/gleicileneteixeira/tiktok-bridge-tiksocket:teste
ghcr.io/gleicileneteixeira/tiktok-bridge-ponte:teste
ghcr.io/gleicileneteixeira/tiktok-bridge-manual-login:teste
```

Nunca `latest`, nunca `main`, nunca `sha-*` nessa montagem manual.
`latest/main/sha-*` só saem em push na `main`. Push na branch de teste
não roda a montagem e não publica nada.

## Pré-requisitos

1. DNS apontando para o IP do servidor:
   - `tiktok-ponte-teste.bigcreditos.com.br`
   - `tiktok-login-teste.bigcreditos.com.br`
2. Volumes externos próprios no Portainer (Volumes → Add volume):
   - `tiktok-teste-tiktok-data`
   - `tiktok-teste-ponte-data`
3. Segredos **novos e próprios do teste**, gerados e guardados no cofre,
   nunca colados em chat/log/print:
   - `TIKSOCKET_TOKEN_TESTE` — `openssl rand -hex 32`
   - `TIKSOCKET_KEY_TESTE` — base64 de 32 bytes, 44 caracteres terminando
     em `=`: `openssl rand -base64 32`
   - `BRIDGE_STATUS_TOKEN_TESTE` — `openssl rand -hex 32`
   - `MANUAL_LOGIN_TOKEN_TESTE` — `openssl rand -hex 32`
   - Opcionais: `BRIDGE_MASTER_KEY_TESTE` (`openssl rand -hex 32`),
     `MANUAL_LOGIN_EXPECTED_USERNAME_TESTE` com o @ da conta de teste.
4. Conta TikTok **de teste**, separada da conta real. Nada de login real
   neste teste.

## Subir a stack de teste

1. Rodar a montagem manual na branch e conferir as três imagens `:teste`
   verdes, sem `latest` novo.
2. Portainer → Stacks → Add stack → nome **`tiktok-teste`**.
3. Colar o conteúdo de `docker-compose.teste.yml` no Web editor.
4. Preencher as variáveis `_TESTE` a partir do cofre. Conferir que
   nenhuma variável aponta para volume, token ou hostname de produção.
5. Deploy. Conferir `tiksocket` e `ponte` em 1/1 e `manual-login` em 0/0
   (desligado por padrão).
6. Abrir `https://tiktok-ponte-teste.bigcreditos.com.br` uma vez com o
   token de teste: ele vira cookie seguro e o endereço fica limpo, sem
   token na URL.

## Caixa TikTok Lite de teste

1. No ATTO/Chatwoot: Configurações → Caixas de Entrada → Adicionar →
   **TikTok Lite**.
2. Nome: **`tiktok-teste`** (nunca reutilizar a caixa de produção).
3. URL da ponte: `https://tiktok-ponte-teste.bigcreditos.com.br`
4. Token da página de status: o `BRIDGE_STATUS_TOKEN_TESTE` do cofre.
5. Salvar e adicionar agentes. A caixa se cadastra sozinha na ponte de
   teste; conferir a mensagem de cadastro na página da ponte de teste.

## Login manual e DM de prova

1. Na stack `tiktok-teste`, definir `MANUAL_LOGIN_REPLICAS_TESTE=1` e
   redeployar **só essa stack**, sem apagar volumes.
2. Abrir o link privado da janela
   (`https://tiktok-login-teste.bigcreditos.com.br/#token=...`, token do
   cofre, canal privado, tratar como senha) e fazer o login da conta de
   teste na mão: QR, código e quebra-cabeça, se pedir.
3. Conferir estado conectado com o @ esperado e leitura autenticada.
   Voltar `MANUAL_LOGIN_REPLICAS_TESTE=0` e redeployar a stack de teste.
4. Recarregar a sessão no processo de eventos e conferir nos logs a
   transição segura, sem segredo.
5. De outra conta, mandar DM única para a conta de teste; conferir
   chegada na caixa `tiktok-teste`, responder pelo ATTO e conferir a
   resposta no TikTok. Repetir com um comentário, resposta até 150
   caracteres.
6. Esperar **10 minutos** e repetir a checagem: continua conectado após
   nova leitura autenticada, contadores e última DM coerentes.
7. Reiniciar só a stack de teste e conferir que a sessão sobrevive ou
   que a queda aparece como desconectado com motivo, nunca conectado
   mentiroso.

## Remover o teste sem tocar na produção

1. Portainer → Stacks → **`tiktok-teste`** → remover a stack.
2. Volumes → remover somente `tiktok-teste-tiktok-data` e
   `tiktok-teste-ponte-data`.
3. ATTO/Chatwoot → excluir somente a caixa **`tiktok-teste`**.
4. Apagar os registros DNS de teste, se não forem reutilizados.
5. Conferir que stack, volumes, caixa e hostname de produção continuam
   intactos. As imagens `:teste` podem ficar no GHCR; elas não afetam
   produção porque nenhuma stack de produção usa essa etiqueta.

## Trocar agora o token de produção que foi exposto

Sim, pode trocar já com a imagem atual, sem esperar o código novo:
o token é só um valor de configuração. Ordem segura:

1. Gerar o token novo no cofre, sem colar em chat.
2. Preparar onde ele é usado: variável `BRIDGE_STATUS_TOKEN` na stack
   `tiktok`, `TIKTOK_BRIDGE_STATUS_TOKEN` na stack do Chatwoot se
   existir, e o campo token da caixa TikTok Lite — mesmo valor novo nos
   três lugares.
3. Salvar a caixa e redeployar só a stack `tiktok` com re-pull, sem
   apagar stack nem volumes. Se a stack do Chatwoot tiver a variável,
   atualizar e redeployar ela também, na mesma janela.
4. Conferir: página da ponte abre com o token novo, token antigo é
   recusado, caixa continua cadastrada e DM ida/volta funciona.
5. Ressalva: com a imagem atual o token ainda viaja na URL da página de
   status. Tirar da URL só vem com o código novo desta branch. Até lá,
   tratar o link como senha, não compartilhar e apagar do histórico.
   Não trocar `TIKSOCKET_TOKEN`/`TIKSOCKET_KEY` nesta rotação: são
   internos e a chave protege a sessão salva.
