# Login manual do TikTok em tela ao vivo — prova de conceito (Etapa 2)

Contêiner isolado, para **uma conta nova com sessão limpa**. A pessoa clica
em conectar, vê o Chromium do servidor numa janela segura, faz todo o login
na mão (QR, código, quebra-cabeça, confirmação) e o serviço salva a sessão
criptografada no formato do TikSocket. O robô **não preenche, não clica e
não arrasta nada** no login.

Não altera Chatwoot/ATTO, não toca na conta existente e não muda a
integração com o chat. No `docker-compose.yml` o serviço nasce com
`replicas: 0` (desligado); só sobe quando o operador mandar.

## Como funciona

```text
Pessoa ──HTTPS──> gateway (8080, token + cookie + expiração)
                     │ proxy interno autenticado
                     ▼
                  websockify/noVNC (127.0.0.1:6081)
                     ▼
                  x11vnc (127.0.0.1:5900) ── Xvfb ── Chromium headed
                                                        │ login manual
                                                        ▼
                              detecta sessão + perfil/@ e grava
                              /data/<conta-nova>/state.bin (Fernet)
                              /data/<conta-nova>/profile.json
```

- Estados: `starting`, `waiting`, `connected`, `expired`, `cancelled`,
  `error` (com motivo em linguagem simples).
- A janela fecha ao conectar, cancelar ou expirar o prazo. Sem reinício
  automático em loop: tentar de novo é decisão da pessoa/operador.
- Se já existir `state.bin`, `profile.json` ou pasta `browser/` na conta,
  o serviço recusa e não sobrescreve nada. Reconexão de conta existente é
  etapa própria, não esta prova.
- Se `MANUAL_LOGIN_EXPECTED_USERNAME` estiver definido e a pessoa logar
  em outra conta, nada é salvo e o estado vira `error` dizendo o @ que
  entrou e o esperado.

## Variáveis (sem valores no repositório)

| Variável | Obrigatória | Uso |
|---|---|---|
| `MANUAL_LOGIN_ACCOUNT` | sim | Nome interno da conta nova, ex. `conta-nova`. Vira a pasta `/data/<nome>`. |
| `MANUAL_LOGIN_TOKEN` | sim | Token forte (32+ caracteres) que abre a janela. Gere com `openssl rand -hex 32`. |
| `TIKSOCKET_KEY` | sim | Mesma chave Fernet do TikSocket, para a sessão salva ser lida por ele. |
| `MANUAL_LOGIN_EXPECTED_USERNAME` | não | @ esperado, sem `@`. Se entrar outra conta, não salva. |
| `MANUAL_LOGIN_TTL_SECONDS` | não | Prazo da janela, 60–1800s. Padrão 600 (10 min). |
| `MANUAL_LOGIN_REPLICAS` | não | `0` desligado (padrão), `1` só durante a prova. |
| `MANUAL_LOGIN_HOSTNAME` | no deploy | Host público da janela no Traefik, com DNS apontando para o servidor. |
| `TIKSOCKET_TZ` | não | Fuso do navegador. Padrão `America/Sao_Paulo`. |

O link para a pessoa é `https://<MANUAL_LOGIN_HOSTNAME>/#token=<token>`.
O token vai depois do `#` de propósito: o navegador não envia essa parte
ao servidor, a página lê, troca por cookie HttpOnly e apaga da barra de
endereço. Mesmo assim, trate o link como senha: canal privado, uso único
na prática (janela exclusiva) e prazo curto.

## Segurança

- VNC e websockify escutam só em `127.0.0.1` dentro do contêiner. A única
  porta é o gateway 8080, atrás de token, cookie `HttpOnly; SameSite=Strict`,
  sessão única (segunda pessoa com o token não entra) e expiração.
- Sem porta de depuração do Chromium, sem `--remote-debugging-port`.
- Nenhum registro de teclas, senha, código, cookies, prints ou vídeo.
  Log só tem estado do login e método HTTP, sem URL nem token.
- Sessão gravada como no TikSocket: `state.bin` criptografado com Fernet
  (0600) + `profile.json`, escrita atômica, pasta 0700.
- O volume `/data` é o mesmo do TikSocket para a conta nova nascer onde
  ele lê. Isso significa que o contêiner de login enxerga o volume inteiro:
  rode só durante a prova, com `replicas: 1`, e volte para `0` ao terminar.
  No produto, o desenho certo é volume/pasta isolada por conta.
- A pasta persistente `browser/` que o TikSocket cria no uso diário guarda
  perfil de Chromium em disco. Volume e permissões são cofre.

## Limites honestos

- Login manual resolve clique/código/quebra-cabeça, mas a automação depois
  do login continua não oficial: o TikTok pode pedir verificação de novo,
  derrubar a sessão ou restringir a conta. Isso precisa estar claro na oferta.
- Uma janela por vez, uma conta por contêiner nesta prova. Várias contas
  simultâneas exigem limite/fila e isolamento por conta (Etapa 3).
- Arrastar quebra-cabeça pelo celular numa tela remota pode ser ruim; a
  janela escala para caber, mas o teste real é com a pessoa no aparelho dela.
- Depois de conectar, quem usa a sessão é o TikSocket/ponte como hoje.
  Esta prova não prova DM/comentário: isso é o teste seguinte, com a conta
  nova apontada na ponte, sem derrubar a primeira.

## Operação da prova (depois do push/deploy aprovados)

1. Definir na stack: `MANUAL_LOGIN_ACCOUNT` novo, `MANUAL_LOGIN_TOKEN`
   gerado na hora, `MANUAL_LOGIN_EXPECTED_USERNAME`, `MANUAL_LOGIN_HOSTNAME`
   com DNS pronto e `MANUAL_LOGIN_REPLICAS=1`. Redeploy só desta stack.
2. Mandar o link com `#token=` para a pessoa por canal privado.
3. Ela faz o login na janela. Conferir estado `connected` e o @ na tela.
4. Voltar `MANUAL_LOGIN_REPLICAS=0` e redeployar, fechando a janela.
5. Apontar a ponte/TikSocket para a conta nova num teste controlado,
   reiniciar e conferir: continua conectada, DM/comentário ida e volta,
   primeira conta intacta.

## Testes locais

```sh
python3 -m unittest discover -s manual-login/tests -v
python3 -m py_compile manual-login/app.py
sh -n manual-login/entrypoint.sh
docker build -t tiktok-manual-login ./manual-login   # se houver Docker
```

Os testes cobrem configuração, formato do perfil, detecção de cookie de
sessão, gravação criptografada/atômica, recusa de sobrescrever conta
existente e autenticação exclusiva/expirável do gateway. Login real no
TikTok, noVNC no navegador/celular e leitura da sessão pelo TikSocket após
reinício só se provam no deploy da prova, com a pessoa presente.
