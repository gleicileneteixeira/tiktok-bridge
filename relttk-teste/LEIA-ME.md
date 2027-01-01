# Teste ReLttk no servidor (leve, sem navegador)

Escolhido: **ReLttk** — DM em tempo real por WebSocket, API local
pronta, Python leve. O outro projeto também é sem navegador na DM,
mas recebe por consulta repetida e traz Playwright nas dependências.

## Antes de ligar (regra de ouro)
1. Stack separada no Portainer: `tiktok-relttk-teste`. Nada na stack
   `tiktok`, nada na caixa de produção.
2. Caixa ATTO de teste própria e webhook dela apontando para
   `https://tiktok-relttk-teste.bigcreditos.com.br/webhook/chatwoot`.
3. **Desligar o robô local da mesma conta antes do QR.** Dois robôs
   na mesma conta derrubam um ao outro.
4. Variáveis na tela da stack (valores só lá, nunca no chat):
   `RELTTK_API_TOKEN`, `TIKSOCKET_TOKEN`,
   `CHATWOOT_INBOX_IDENTIFIER_TESTE`, `CHATWOOT_WEBHOOK_SECRET_TESTE`,
   `BRIDGE_STATUS_TOKEN_TESTE`, `BRIDGE_PANEL_PASSWORD` (nova, não a padrão).
5. Sem imagem própria: relttk e adaptador sobem do GitHub (fork dela,
   commit fixado) dentro da stack; a ponte usa a imagem atual dela.
   O adaptador exige o push desta pasta na branch
   `fix/status-conexao-real` antes de subir a stack.

## QR (passo da Gleice, na hora)
Painel com URL: **https://tiktok-relttk-teste.bigcreditos.com.br/**
Entrar com usuário `admin` e a senha `BRIDGE_PANEL_PASSWORD` que está
nas variáveis da stack no Portainer (nunca mandar a senha no chat).
O painel mostra o QR grande, estado aguardando/conectado e botão
**Pedir QR / Gerar outro QR**. Ler com o celular e aceitar no TikTok.
Se pedir verificação (2FA), o painel mostra igual ao código antigo:
botão **Enviar código por email**, campo para digitar o código recebido
e botão **Enviar código**, com estado/erro em português na tela. Se o
TikTok barrar por excesso de tentativas, esperar e tocar em enviar de
novo — não ficar clicando. Sessão fica no volume
`relttk-session`; não apagar.

## Prova que vale
DM nova de outra conta caindo na caixa de teste do ATTO com nome/@,
resposta pelo ATTO chegando à pessoa, CPU/memória baixas no Portainer
e sessão segurando com o robô local desligado. Sem isso, não declarar
funcionando. Comentários ficam fora deste primeiro teste.

## Risco honesto
Projeto não oficial, engenharia reversa: pode quebrar quando o TikTok
mudar a assinatura e automatizar pode restringir a conta. IP do
servidor é de fora do Brasil — a sessão pode cair como caiu antes;
se cair, volta o robô local e nada se perde.

- Na tela de verificação ficam sempre visíveis **Pedir novo QR** e **Excluir sessão e gerar novo QR** (com confirmação; apaga só a sessão salva do robô, sem tocar conversas/ATTO). Se o TikTok ainda estiver no limite de tentativas, o erro aparece em português e é só esperar e tocar de novo — nenhum código é enviado sozinho.
