# Deploy da ponte TikTok no Portainer (stack separada)

> Stack **separada** só do TikTok. Não mexe na stack do Chatwoot e não
> muda nada no código do Chatwoot: a ponte usa a caixa **TikTok Lite**
> que o Chatwoot já tem. Rollback é remover a stack no Portainer e excluir
> a caixa. A stack é Swarm — ela **não constrói imagens**: o que roda
> são as imagens prontas no GHCR, construídas pelo GitHub Actions
> (ver `.github/workflows/build-images.yml`).

> **Cadastro automático:** ao criar a caixa TikTok Lite no Chatwoot, o
> próprio Chatwoot entrega o identifier e o secret para a ponte
> (`POST /register-inbox`). Não é mais preciso copiar identifier e
> secret para as variáveis da stack — a ponte sobe sem caixa e a caixa
> chega sozinha quando é criada. As variáveis
> `CHATWOOT_INBOX_IDENTIFIER` e `CHATWOOT_WEBHOOK_SECRET` continuam
> existindo, mas são opcionais: só fazem falta no fluxo manual antigo
> (caixa API).

## 0. Antes de tudo — o que precisa estar pronto

1. **Código no GitHub.** O repositório `gleicyleneteixeira/tiktok-bridge`
   precisa existir e a Action `build-images` precisa ter ficado verde
   (no GitHub: repositório → **Actions** → último run com ✔). Sem as
   imagens publicadas, a stack não sobe. Se o repositório tiver outro
   nome, use a URL dele no passo 5.
2. **DNS apontado.** O endereço da página de status é
   `tiktok-ponte.bigcreditos.com.br` — precisa existir um registro
   (A ou CNAME) apontando para o IP do servidor, o mesmo IP de
   `atender.bigcreditos.com.br`. Sem DNS, o Traefik não emite o
   certificado e a página não abre. (Se preferir outro host, troque o
   valor da variável `BRIDGE_HOSTNAME` no passo 5 e use o mesmo host
   no webhook do passo 3.)
3. **Disco e memória.** O servidor já chegou a 97% de disco uma vez.
   As imagens somam cerca de 2 GB no pull. Confira no Portainer o uso
   de disco do ambiente e deixe pelo menos **3 GB livres**. A ponte
   usa no máximo 1 GB de RAM por serviço (limite da stack).
4. **Volumes criados** (passo 1) e **caixa TikTok criada** (passo 3).

## 1. Criar os dois volumes no Portainer

No Portainer: **Volumes → Add volume**.

1. Name: `tiktok-bridge-tiktok-data` → **Create the volume**.
2. De novo: Name: `tiktok-bridge-ponte-data` → **Create the volume**.

Os volumes são externos e sobrevivem à remoção da stack — é neles que
fica a sessão do TikTok. Remover a stack não apaga a sessão; só apagar
os volumes apaga (aí precisa logar por QR de novo).

## 2. Apontar o DNS

No painel onde o domínio `bigcreditos.com.br` é gerenciado, crie o
registro para `tiktok-ponte.bigcreditos.com.br` apontando para o IP do
servidor (o mesmo IP de `atender.bigcreditos.com.br`). Aguarde a
propagação antes do passo 7 — sem DNS, a página de status não abre.

## 3. Criar a caixa "TikTok Lite" no Chatwoot (conta 1)

1. No Chatwoot: **Configurações → Caixas de entrada → Adicionar caixa de entrada**.
2. Escolher **TikTok Lite**.
3. Nome: `TikTok`.
4. Informar a URL da ponte (o mesmo host do passo 2):
   `https://tiktok-ponte.bigcreditos.com.br`
5. Salvar. O Chatwoot cadastra a caixa na ponte sozinho — não precisa
   copiar identifier nem secret para lugar nenhum. A página de status
   da ponte passa a mostrar a caixa cadastrada.
6. **Fluxo manual antigo (só se a caixa for do tipo API):** criar a
   caixa **API**, copiar o identifier e o secret mostrados e colocá-los
   nas variáveis `CHATWOOT_INBOX_IDENTIFIER` e `CHATWOOT_WEBHOOK_SECRET`
   da stack (passo 5). Nesse caso, deixe o "HMAC" da caixa DESLIGADO —
   se ligar, a ponte não consegue criar os contatos (ela não tem o
   token HMAC).

## 4. Gerar os 3 tokens

São três valores aleatórios (um protege a API do robô, um criptografa
a sessão do TikTok, um protege a página de status). Sem terminal: no
Portainer, abra **Containers**, clique em qualquer container, abra
**Console** → **Connect** e rode (um de cada vez, anote os 3 valores).

Os dois tokens de proteção (`TIKSOCKET_TOKEN` e `BRIDGE_STATUS_TOKEN`)
podem ser hex:

```bash
openssl rand -hex 32
```

A chave da sessão (`TIKSOCKET_KEY`) **não pode ser hex** — tem que ser
uma chave Fernet (44 caracteres base64 de 32 bytes). Gere com:

```bash
python3 -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

Ou use um gerador de senhas online. Nunca coloque esses valores no
GitHub nem no chat — só nas variáveis da stack, no passo 5.

## 5. Criar a stack no Portainer (via repositório Git)

1. No Portainer: **Stacks → Add stack**.
2. **Name:** `tiktok-bridge`.
3. **Build method:** escolha **Git repository**.
4. **Repository URL:**
   `https://github.com/gleicyleneteixeira/tiktok-bridge`
   (se o repositório tiver outro nome, use a URL dele).
5. **Repository reference:** `refs/heads/main`.
6. **Compose path:** `docker-compose.yml`.
7. Em **Environment variables**, adicione uma por uma (botão de
   adicionar variável). De onde sai cada valor:

   | Variável | Valor |
   |---|---|
   | `IMAGE_TAG` | `latest` (só mude para voltar uma versão — ver passo 9) |
   | `TIKSOCKET_TOKEN` | 1º valor gerado no passo 4 |
   | `TIKSOCKET_KEY` | 2º valor gerado no passo 4 |
   | `TIKSOCKET_TZ` | `America/Sao_Paulo` |
   | `TIKTOK_ACCOUNT` | `default` |
   | `CHATWOOT_URL` | `https://atender.bigcreditos.com.br` |
   | `CHATWOOT_INBOX_IDENTIFIER` | (opcional — só no fluxo manual da caixa API; com a caixa TikTok Lite o cadastro é automático) |
   | `CHATWOOT_WEBHOOK_SECRET` | (opcional — idem) |
   | `BRIDGE_STATUS_TOKEN` | 3º valor gerado no passo 4 — **obrigatório**: além de proteger a página de status, é ele que autentica o cadastro automático da caixa (`POST /register-inbox`). Sem ele, o endpoint fica desativado e a caixa Lite não consegue se cadastrar. |
   | `BRIDGE_HOSTNAME` | `tiktok-ponte.bigcreditos.com.br` (mesmo do passo 2) |
   | `COMMENT_POLL_SECONDS` | `300` |
   | `COMMENT_BLOCK_WORDS` | (vazio — só preencha se quiser ignorar comentários com certas palavras) |
   | `LOG_LEVEL` | `INFO` |

   Se alguma variável ficar vazia por engano, a ponte recusa subir e
   diz na tela de logs quais faltam (ver passo 6). As duas variáveis da
   caixa (`CHATWOOT_INBOX_IDENTIFIER` e `CHATWOOT_WEBHOOK_SECRET`) podem
   ficar vazias: a ponte sobe sem caixa e aguarda o cadastro automático.
   Se uma delas estiver preenchida na stack, ela tem precedência sobre
   o cadastro automático.
8. Clique em **Deploy the stack** e aguarde. No ambiente Swarm, a
   stack é criada como stack Swarm.

## 6. Conferir que subiu

1. Em **Stacks → tiktok-bridge**, os dois serviços (`tiktok-bridge_tiksocket`
   e `tiktok-bridge_ponte`) precisam estar com status de execução
   (1/1 réplica).
2. Se algum não subir, abra o serviço → **Logs** e veja o erro
   (os erros mais comuns estão no passo 10).
3. A ponte sobe mesmo que o TikSocket ainda esteja iniciando — ela fica
   tentando reconectar sozinha.

## 7. Primeiro login por QR (com ela presente, ~10 min)

1. Abra a página de status: `https://tiktok-ponte.bigcreditos.com.br/`
   e entre com o login do painel (**padrão: usuário `admin`, senha
   `adminadmin`**; depois dá para trocar em **Configurações → Acesso ao
   painel** ou por `PANEL_LOGIN_USER` / `PANEL_LOGIN_PASSWORD` nas
   variáveis do serviço). O link privado
   `https://tiktok-ponte.bigcreditos.com.br/?token=<BRIDGE_STATUS_TOKEN>`
   também continua valendo (o `<BRIDGE_STATUS_TOKEN>` é o 3º valor
   gerado no passo 4); a nova senha definida no painel também vale como
   token em `/?token=<senha>`.
2. A página mostra o QR. No celular, abra o TikTok → **Perfil** → toque
   no ícone de escanear (canto superior) → escaneie o QR.
3. Se o TikTok pedir código por SMS/e-mail, digite o código na página.
4. A página muda para **"Conectado"** e mostra a conta. Pronto.

## 8. Testar a ida e a volta

1. De outra conta do TikTok, mande uma DM para a conta ligada.
2. Em até ~25 s ela aparece no Chatwoot, na caixa TikTok.
3. Responda no Chatwoot e confirme que a resposta chega no TikTok.
4. Comente num vídeo da conta e confirme que o comentário vira uma
   conversa no Chatwoot (até ~5 min).
5. Responda o comentário com até 150 caracteres e confirme no TikTok.

## 9. Como funciona o cadastro automático (endpoint da ponte)

Quando a caixa TikTok Lite é criada no Chatwoot, o Chatwoot chama:

```
POST https://tiktok-ponte.bigcreditos.com.br/register-inbox
Authorization: Bearer <BRIDGE_STATUS_TOKEN>
Content-Type: application/json

{"identifier": "...", "secret": "...", "webhook_url": "...", "inbox_name": "..."}
```

Respostas: `200 {"ok": true}` quando grava; `401 {"error": "unauthorized"}`
sem token válido (e o endpoint fica desativado se `BRIDGE_STATUS_TOKEN`
não estiver configurado — nunca aceita cadastro sem autenticação);
`400 {"error": "invalid_json"}` com corpo inválido e
`400 {"error": "missing_fields"}` sem `identifier` ou `secret`.

O cadastro fica salvo no banco da ponte (volume `tiktok-bridge-ponte-data`)
e sobrevive a reinícios. Criar outra caixa substitui o cadastro anterior
(uma ponte = uma conta TikTok). Se as variáveis de ambiente da caixa
estiverem preenchidas na stack, elas valem mais que o cadastro.

Enquanto não há caixa cadastrada, a ponte sobe normal, a página de status
mostra "nenhuma caixa cadastrada" e as DMs/comentários que chegam aguardam
— são tentados de novo na próxima sincronização, sem se perder.

## 10. Atualizar depois (quando o código mudar)

1. O push no GitHub dispara a Action, que publica imagens novas.
2. No Portainer: **Stacks → tiktok-bridge** → **Re-pull image and
   redeploy** (puxa as imagens novas e recria os serviços).
3. Para voltar uma versão anterior: veja em **Actions** no GitHub o SHA
   do build anterior e coloque `IMAGE_TAG=sha-<sha>` nas variáveis da
   stack (Stacks → tiktok-bridge → **Editor** → Environment variables),
   depois **Update the stack**.

## 11. Se algo der errado

- **Pull com "unauthorized" ou "not found":** a Action ainda não rodou
  ou o pacote do GHCR está privado. Confira a Action verde no GitHub
  e, no GitHub, abra o pacote e deixe a visibilidade pública.
- **Página de status diz "nenhuma caixa cadastrada":** a caixa TikTok
  Lite ainda não foi criada, ou o cadastro não chegou. Confira se o
  `BRIDGE_STATUS_TOKEN` da stack é o mesmo que o Chatwoot usa para
  chamar o `/register-inbox` e crie a caixa de novo. Sem
  `BRIDGE_STATUS_TOKEN` o endpoint fica desativado.
- **Ponte reiniciando e dizendo que faltam variáveis:** alguma variável
  do passo 5 ficou vazia. Abra a stack → **Editor** → confira as
  variáveis e clique em **Update the stack**. (As variáveis da caixa
  podem ficar vazias — só `TIKSOCKET_TOKEN` e `CHATWOOT_URL` são
  obrigatórias.)
- **Serviço com erro de rede `minha_rede`:** a rede tem que existir —
  é a mesma rede do Chatwoot. Confira em **Networks** no Portainer.
- **Página de status não abre / erro de certificado:** o DNS do passo 2
  ainda não propagou (aguarde), ou o host está diferente do
  `BRIDGE_HOSTNAME` da stack.
- **Erro de middleware no Traefik:** a label `sslheader@docker` é a
  mesma da stack do Chatwoot — se a de lá terminar diferente (por
  exemplo `@file`), copie o valor exato da stack do Chatwoot.
- **TikSocket não sobe:** veja o log dele — o erro mais comum é falta
  de disco/RAM.
- **Webhook não chega:** confira se o `webhook_url` da caixa no Chatwoot
  é igual ao host da ponte.
- **Mensagem não sai do Chatwoot para o TikTok:** a ponte avisa dentro
  da própria conversa no Chatwoot, com o motivo.

## 12. Desligar tudo (rollback)

1. No Portainer: **Stacks → tiktok-bridge** → **Remove the stack**.
2. No Chatwoot, exclua a caixa "TikTok" (Configurações → Caixas de
   entrada → excluir).
3. Nada do Chatwoot foi alterado — não há nada para desfazer no código.
   Os volumes continuam existindo, então a sessão do TikTok fica salva:
   para ligar de novo, basta criar a stack outra vez (a sessão volta
   sem precisar de QR, salvo se a chave `TIKSOCKET_KEY` mudar).
4. Para apagar tudo mesmo (inclusive a sessão): em **Volumes**, exclua
   `tiktok-bridge-tiktok-data` e `tiktok-bridge-ponte-data`. Aí o
   próximo deploy pede login por QR de novo.

## 13. Fallback manual (só se o Portainer não for possível)

```bash
# Copiar a pasta para o servidor e entrar nela:
cd /opt/tiktok-bridge
cp .env.example .env   # preencher com os valores do passo 5
docker compose config  # só valida o arquivo; tem que sair sem erro
docker stack deploy -c docker-compose.yml tiktok-bridge
docker service logs -f tiktok-bridge_ponte
docker service logs -f tiktok-bridge_tiksocket
# Desligar: docker stack rm tiktok-bridge
```
