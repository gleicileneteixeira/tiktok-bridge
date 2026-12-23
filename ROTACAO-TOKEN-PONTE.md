# Rotação do token da ponte (token antigo foi exposto)

O token antigo da página de status apareceu em chat/print/URL. Ele deve ser
considerado vazado. **Não cole o valor antigo nem o novo em chat, print ou
URL compartilhada.** Gere o novo direto no servidor/stack.

## Ordem segura para não quebrar

1. **Prepare o novo sem trocar ainda:** gere um valor novo forte no seu
   gerenciador de senhas/cofre (ex.: `openssl rand -hex 32` no servidor).
   Guarde só no cofre. Não envie para ninguém.
2. **Atualize primeiro quem chama a ponte:** na caixa TikTok Lite do ATTO,
   campo do token da página de status, e em qualquer automação que use
   `Authorization: Bearer`, deixe o valor novo pronto para salvar — mas só
   salve no passo 4, junto com a stack, para não ficar um lado com token
   velho e outro com novo.
3. **Stack da ponte (Portainer):** troque `BRIDGE_STATUS_TOKEN` pelo valor
   novo. Se a stack do Chatwoot tiver `TIKTOK_BRIDGE_STATUS_TOKEN`, troque
   pelo **mesmo** valor novo. Não mexa em `TIKSOCKET_TOKEN`/`TIKSOCKET_KEY`
   nesta rotação (são outros segredos; trocar a chave derruba a sessão).
4. **Salve a caixa e redeploye só a stack `tiktok`** com re-pull, sem apagar
   stack nem volumes. Não desconecte a conta do TikTok.
5. **Primeiro acesso:** abra a página da ponte uma única vez pelo link
   privado com o token novo na URL. A ponte troca por cookie HttpOnly e
   redireciona para `/` limpo. A partir daí, links internos vão sem token.
   Apague esse link do histórico do navegador.
6. **Confira depois:**
   - página abre em `/` sem token na barra e mostra estado provado;
   - `GET /login` com Bearer novo responde; com token antigo responde 401;
   - caixa TikTok Lite continua cadastrada/conectada à ponte;
   - DM de teste chega e resposta volta (prova pós-deploy);
   - logs não mostram token, cookie nem código.
7. **Se algo quebrar:** volte `BRIDGE_STATUS_TOKEN` e o campo da caixa para
   o valor anterior **só para recuperar**, corrija o passo que faltou e
   repita a rotação. Não deixe o token exposto valendo como solução final.

## Recarga da sessão após login manual

Depois que a janela manual salvar a sessão da conta nova:

1. Volte `MANUAL_LOGIN_REPLICAS=0` e redeploye, fechando a janela.
2. Chame `POST /session/reload` na ponte autenticado por cookie/Bearer
   (nunca token na URL). O TikSocket para o listener, descarta contextos
   em cache, relê `state.bin`/`profile.json`, faz leitura autenticada e só
   reinicia o listener se a prova passar.
3. Confira nos logs: `session reload: listener restarted...` e
   `Sessão provada por leitura autenticada...`, sem segredos.
4. Repita a checagem depois de 10 minutos e teste DM real ida/volta.
