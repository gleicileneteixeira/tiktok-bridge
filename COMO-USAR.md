# TikTok no Chatwoot — como usar

## O que é

As DMs do TikTok chegam no Chatwoot, na caixa **TikTok**, e você
responde lá, igual ao WhatsApp. A aba **Comentários** do painel do
robô é sempre viva para leitura, mesmo com a automática desligada
(desligada só não responde sozinho), com filtros e backlog
“Aguardando resposta”. Automática você liga na própria aba
**Comentários** (ou em **Fluxo/Automação**, é a mesma configuração)
escolhendo o período (24h/7/30 dias ou só daqui para frente; sem
marcar, não liga): ele responde direto no TikTok (ex.: comentou
`quero` ou `kit`). Aparecer no Chatwoot é escolha separada na aba
**Comentários** ou em **Fluxo/Automação**: não enviar, todos, só com
palavra-chave ou só aguardando resposta. Sem escolher, nenhum vai.
Quem for cai em conversa separada da DM, identificada como
**💬 Comentário no TikTok**; responder por lá volta como resposta
ao comentário. A leitura é leve:
ficar de olho na página de comentários do TikTok Studio
(tiktokstudio/comment), sem varrer vídeos; notificações só de
reserva se o Studio voltar vazio. A aba mostra a última conferência (notificações,
comentários achados e aguardando): se o TikTok demorar ou falhar
várias vezes, a leitura de comentários pausa por proteção do
computador, com aviso e botão **Retomar** na aba — as DMs
continuam normais. O botão **Atualizar comentários agora**
confere o TikTok Studio na hora.

## Criar a caixa (cadastro automático)

1. No Chatwoot: **Configurações → Caixas de entrada → Adicionar caixa
   de entrada → TikTok Lite**.
2. Dê o nome e salve. Pronto — o Chatwoot cadastra a caixa na ponte
   sozinho. Não precisa copiar identifier nem secret para lugar nenhum.
3. Se a página de status da ponte disser **"nenhuma caixa cadastrada"**,
   a caixa ainda não foi criada (ou o cadastro não chegou): crie a caixa
   de novo e atualize a página.

## Primeiro login (só uma vez)

1. Abra o painel do robô e entre com usuário e senha (padrão
   `admin` / `adminadmin`; troque no bonequinho de usuário no topo do painel).
2. Escaneie o QR com o TikTok no celular: **Perfil → ícone de escanear**.
3. Se pedir código por SMS ou e-mail, digite o código na página.
4. Quando a página disser **"Conectado"**, está pronto.

## Quando a sessão cair

Se aparecer uma conversa **"TikTok — status"** no Chatwoot avisando que
o robô desconectou, é só abrir a página de status e escanear o QR de
novo (leva ~1 minuto). As mensagens que chegaram enquanto estava fora
aparecem depois, quando reconectar.

## Se o TikTok pedir código ou quebra-cabeça

- **Código:** chega por SMS ou e-mail. Digite na página de status, no
  campo "Código recebido".
- **Quebra-cabeça:** a página mostra a foto. Informe de onde a peça está
  e para onde ela vai (é o campo "Arrastar"). Se não conseguir, feche e
  escaneie o QR de novo.

## Limites — o que NÃO dá para fazer

- **DM só manda texto.** Se você anexar imagem, áudio ou arquivo na
  resposta, ele não vai — a ponte avisa na conversa.
- **Resposta de comentário: no máximo 150 caracteres.** Se passar, não
  envia e a ponte avisa na conversa. Resuma e mande de novo.
- **Quem nunca falou com a conta:** só recebe 1 mensagem até aceitar.
- **Demora:** DM chega em até ~25 segundos; comentário em até ~15 minutos.
- **Comentário no Chatwoot só conforme o filtro** que você
  escolher no painel (não enviar/todos/palavra-chave/aguardando),
  em conversa separada identificada como comentário. Com a
  automática ligada, a resposta vai direto no comentário do TikTok, em rodadas
  de até 10, só dentro do período escolhido e sem resposta nossa.
  Antigo demais (mais de 30 dias) fica antigo ignorado, já respondido
  nunca repete, e o backlog aguardando você pode responder no botão
  da aba ou deixar só daqui para frente. Confere o TikTok Studio a cada ~15 min, sem varrer vídeos.
- **Solicitações de mensagem:** quem nunca falou com a conta cai em
  Solicitações no TikTok e a DM não aparece enquanto não aceitar. O
  robô aceita todas automaticamente (inclusive as já paradas), em
  rodadas pequenas, e a mensagem cai no Chatwoot sem duplicar. Dá
  para desligar em **Fluxo/Automação** no painel do robô. Aviso:
  aceitar todas também deixa spam entrar. Só solicitação de
  mensagem — login e segurança ele nunca aceita. Se o TikTok web
  da conta não mostrar a entrada de solicitações, o painel avisa
  que não está disponível nesta versão/conta, em vez de fingir que
  aceitou; aí é aceitar na mão no TikTok.
- **Visto (tique):** depois que sua resposta entrega, ela fica
  aguardando visto. O visto aparece quando a pessoa responder na
  conversa ou quando o TikTok mostrar o **"Visto" escrito** na
  conversa, mesmo sem ela responder: o robô confere esse indicador
  nas leituras que já faz e numa vigia leve (poucas conversas por
  rodada, só as aguardando visto e sem mensagem não lida sua, para
  não marcar a dela como lida). Se a pessoa desligou o status de
  leitura (Read status) no TikTok, o indicador não aparece — aí a
  falta do visto não prova que ela não leu, e o robô não inventa
  visto sem prova. A vigia pode ser desligada com
  `SEEN_WATCH_ENABLED=false`.
- **PC desligado à noite:** o robô guarda o último sinal de vida.
  Ao religar, o que chegou enquanto estava fora (até 7 dias para
  trás) entra no ATTO mesmo com mais de 24 horas; anterior a isso
  continua antigo segurado. Conversa lida no celular também é
  conferida quando a prévia muda.
- **Reenvio automático seguro:** se o envio falhar com certeza de
  que não foi (erro do robô antes de confirmar), ele tenta de novo
  sozinho em alguns minutos, sem duplicar. Se o resultado for
  incerto (demorou demais), ele NÃO repete: avisa para conferir a
  conversa antes de reenviar na mão.
- **Comentário pelo TikTok Studio:** a fonte principal é a página
  tiktokstudio/comment (uma página só, até 20 por rodada, aba
  fechada ao terminar). Se ela voltar vazia, as notificações de
  comentário entram de reserva. Sem o id real do comentário/vídeo,
  ele fica aguardando visível e o robô não finge resposta.
- **Mensagem antiga não volta como nova:** o robô guarda a data/hora
  da última mensagem conhecida de cada conversa e só entrega como
  nova a próxima depois dela. Antiga aparecendo hoje (inclusive de
  solicitação antiga aceita) fica registrada como histórico, com
  aviso nos eventos, sem entrar no Chatwoot carimbada de hoje e sem
  disparar automática. Na aba DMs do painel, a bolha mostra a hora
  original do TikTok.

## Riscos — leia com calma

- O robô é contra os termos do TikTok. A conta **pode ser limitada**.
  Se o TikTok começar a pedir verificação toda hora, é sinal para
  pausar e avaliar.
- O robô age como se fosse você: tudo que ele responde sai em nome da
  conta. Não há separação entre "robô" e "pessoa" para o TikTok.
- Se o TikTok mudar o site, o robô pode parar até atualizar. A página
  de status mostra o erro.

## Desligar

Avise para desligar: remove-se a stack no Portainer
(**Stacks → tiktok-bridge → Remove the stack**) e a caixa TikTok é
excluída do Chatwoot. Nada do Chatwoot muda — é só parar. Os volumes
continuam, então a sessão fica salva para ligar de novo sem QR.


## Memória do computador

**Modo leve é o padrão** para não esquentar o computador: DM é
prioridade e comentários/visto/solicitações em fundo ficam pausados
até você ligar **Leituras pesadas** no painel (aí comentários no
máximo 1 vez por hora, sem varrer vídeo). O robô local tem limite
de **0,75 CPU e 1,5 GB**; para valer numa instalação antiga, recrie
uma vez pelo `2-LIGAR.bat` na pasta original, preservando `.env`,
volumes e sessão. O início automático que você configurou continua:
ele liga sozinho, só que leve. Desligar o robô no painel também
fecha a página escondida, sem apagar a sessão.


## Comentários: ATTO, IA, curtir, chamar no DM e macro

- Na aba **Comentários**, cada comentário tem **Responder**, **✨ Responder com IA** (só sugere/melhora seu texto; você confere e envia), **💬 Chamar no DM** (texto conferido por você, só no seu clique), **❤️ Curtir** e **Responder + chamar no DM + curtir**. Passo já feito não repete.
- **Comentários no ATTO** é escolha sua no painel: não enviar, todos, só palavra-chave ou só aguardando. Quem for cai em conversa separada identificada como comentário.
- **Macro** em Fluxo/Automação nasce desligada: ligando, você escolhe passos (responder/DM/curtir), palavras-chave, período, textos, limite por rodada e pausa. Período é só a primeira puxada; depois só comentários novos.
- CPU/memória: os limites novos só valem recriando os contêineres uma vez pelo `2-LIGAR.bat` na pasta original, preservando `.env`, volumes e sessão.
