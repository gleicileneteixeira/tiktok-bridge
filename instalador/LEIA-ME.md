# Autoinstalador do robô TikTok — máquina ou servidor

Trocou de computador, formatou, ou quer subir num servidor novo?
É só pegar esta pasta no Git e seguir daqui. **Nenhum segredo mora
nesta pasta**: as chaves do robô são criadas na hora, na sua máquina,
e ficam só no arquivo `.env` que o instalador gera. Nunca mande o
`.env` para ninguém e nunca suba ele para o Git.

## Antes de tudo — a regra de ouro

**Um robô só logado por conta.** Se o robô antigo (computador ou
servidor) ainda estiver ligado na mesma conta, desligue ele antes de
ligar o novo. Dois robôs na mesma conta derrubam um ao outro.

O login é por QR code, igual televisão: **a senha nunca é guardada**.
A aba Comentários mostra os comentários chegando mesmo com a
automática desligada, pela página de comentários do TikTok
Studio — sem varrer vídeos, para não consumir a memória do PC. Automática nasce desligada; ao ligar no
painel em Fluxo/Automação, escolha o período (24h/7/30 dias ou só
daqui para frente) para responder direto no TikTok, sem ir ao ATTO. Até 3 contas no mesmo robô
vai bem; mais que isso pesa na máquina.

## O que você precisa ter em mãos

1. O endereço do seu Chatwoot/ATTO (ex.: `https://atender.bigcreditos.com.br`).
2. O **identificador** e o **segredo** da caixa TikTok Lite do ATTO
   (Configurações → Caixas de entrada → sua caixa TikTok).
3. **Só na máquina de casa:** o token do túnel Cloudflare, para o ATTO
   conseguir chamar a ponte da sua casa sem abrir porta no roteador.
   O túnel aponta para `http://ponte:8080`.
4. **Só no servidor:** um domínio apontando para o servidor
   (ex.: `tiktok-ponte.seudominio.com.br`), para o HTTPS automático.

Os itens 2 e 3 são os únicos valores que você cola. O resto o
instalador cria sozinho.

---

## Jeito 1 — No seu computador (Windows)

1. Baixe esta pasta do Git (botão **Code → Download ZIP** no GitHub,
   ou `git clone`) e descompacte num lugar fixo, por exemplo
   **Documentos**. Não deixe dentro de Downloads.
2. Abra a pasta `instalador/windows` e clique em **`1-INSTALAR.bat`**.
   - Se ele disser que falta o Docker, ele abre a página: instale o
     **Docker Desktop**, abra, espere ficar verdinho e clique no
     `1-INSTALAR.bat` de novo.
   - Ele cria o ícone **TikTok Motor** na área de trabalho (com o
     símbolo do TikTok), pergunta se quer ligar sozinho ao ligar o
     computador e cria o `.env` com as chaves novas. Se já houver
     um atalho antigo com outro nome, ele é trocado por este, sem
     duplicar.
   - Se já existir `.env`, ele **não apaga nada** — instalação de novo
     por cima preserva a configuração.
3. Abra o arquivo `.env` no Bloco de Notas e cole os 3 valores onde
   está `COLE_AQUI`: identificador da caixa, segredo da caixa e token
   do túnel. Salve.
4. Desligue o robô antigo da mesma conta (regra de ouro, acima).
5. Clique no ícone **TikTok Motor** da área de trabalho. Ele liga o
   robô (a primeira vez demora alguns minutos baixando as peças; não
   feche a janela até terminar) e abre o painel. Entre com usuário e
   senha, toque em **Pedir QR** e leia com o TikTok do celular
   (Perfil → ícone de escanear).

## No dia a dia: o ícone TikTok Motor

É só clicar no ícone **TikTok Motor** da área de trabalho:

- Se o robô já estiver ligado, ele só abre o painel, rapidinho.
- Se estiver desligado, ele confere o Docker, liga o robô e abre o
  painel quando estiver pronto. Se algo faltar (Docker fechado,
  valor não colado), a janela explica em linguagem simples o que
  fazer — nada de página morta.
- **Fechar a aba do painel não desliga o robô.** Ele continua
  atendendo com a aba fechada.
- Para desligar de verdade: botão **Desligar robô** no painel ou
  **`3-DESLIGAR.bat`** na pasta (não apaga nada, a sessão fica
  guardada).
- Seu computador precisa ficar ligado para o robô atender;
  desligou o computador, ele pausa até ligar de novo — aí é só
  clicar no ícone outra vez.

Ligar sozinho ao ligar o computador: **`5-LIGAR-AUTOMATICO.bat`**
liga, **`6-NAO-LIGAR-AUTOMATICO.bat`** desliga. O `2-LIGAR.bat` e o
`4-ABRIR-PAINEL.bat` continuam funcionando como antes; o ícone faz
os dois de uma vez.

## Jeito 2 — No seu computador (Linux) ou num servidor

Precisa de Docker com o plugin Compose instalados. Um comando só:

```bash
# Na máquina de casa (painel em http://localhost:8080, com túnel):
./instalador/instalar.sh --modo maquina

# Num servidor (HTTPS automático pelo Caddy, sem túnel):
./instalador/instalar.sh --modo servidor --dominio tiktok-ponte.seudominio.com.br
```

O que ele faz, nesta ordem:

1. Confere se o Docker está presente (se faltar, ele avisa e para —
   não instala nada escondido).
2. Copia o compose certo para a pasta de destino
   (`~/robo-tiktok` por padrão; troque com `--pasta /caminho`).
3. Se ainda não houver `.env`, cria um com chaves novas geradas na
   hora (permissão `600`, só você lê). Se já houver, **preserva**.
4. Sobe os contêineres e mostra o próximo passo.

Depois, edite o `.env` da pasta de destino, cole os valores
`COLE_AQUI` (identificador e segredo da caixa; no modo máquina,
também o token do túnel) e rode o mesmo comando de novo para ligar
com tudo preenchido. Para só preparar sem subir nada (conferir
antes), use `--sem-subir`.

No servidor, o webhook da caixa no ATTO aponta para
`https://<seu-dominio>/webhook/chatwoot`. Na máquina de casa, aponta
para o endereço do túnel + `/webhook/chatwoot`.

## Trocou de computador / formatou — e agora?

1. Pegue esta pasta no Git de novo e instale como acima.
2. Se você guardou uma cópia do `.env` antigo num lugar seguro,
   coloque ele na pasta nova **antes** de ligar: as chaves e a
   sessão criptografada continuam as mesmas.
3. Se não guardou, sem problema: o instalador cria chaves novas,
   você cola identificador/segredo/túnel de novo e lê o QR outra
   vez. A sessão antiga no TikTok pode pedir confirmação — é normal.
4. Os volumes do Docker guardam a sessão e o banquinho de IDs das
   mensagens. **Não apague os volumes** numa atualização: sem eles,
   mensagem antiga pode voltar a parecer nova. Atualizar a imagem
   não apaga volume.

## Atualizar a versão (botão no painel)

Para saber em qual versão você está, clique no **bonequinho de
usuário no topo do painel**: lá dentro ficam o **GitHub**, a
**Versão atual: sha-…** com o botão **⬆ Atualizar versão** logo
abaixo dela e a **Documentação**. Ele busca a
imagem nova no repositório e atualiza nesta máquina sozinho:
sessão, `.env` e dados ficam como estão (só troca a imagem do robô
e da ponte). Se já estiver na versão mais nova, ele avisa. Se
falhar, o erro aparece na tela e ele tenta voltar para a versão
anterior. Instalação antiga, ainda sem o serviço atualizador:
faça a primeira atualização pelo `2-LIGAR.bat`; depois o botão
funciona sozinho.

## Como saber que funcionou de verdade

"Conectado" na tela não é prova. A prova é:

1. Mandar uma DM nova de **outra conta** para a conta do robô.
2. Ela cair no ATTO com **nome e @** da pessoa.
3. Responder pelo ATTO e a resposta **chegar na pessoa**.

Só depois disso dizemos que funcionou.

## Problemas comuns

- **Tela de entrar no painel:** usuário `admin`, senha `adminadmin`
  (padrão). Troque no **bonequinho de usuário no topo do painel** ou no
  `.env` (`BRIDGE_PANEL_USER`/`BRIDGE_PANEL_PASSWORD`) e reinicie.
  Esqueceu a senha trocada na tela? Ela fica guardada no robô;
  peça ajuda antes de apagar qualquer volume.
  uma vez; o navegador guarda a autorização.
- **Sessão caiu / pediu QR de novo:** normal de tempos em tempos.
  Abra o painel, peça QR novo e leia. Não fique lendo QR em loop se
  o TikTok avisar risco na conta — pare e avalie.
- **Mensagem não chega no ATTO:** confira se o webhook da caixa
  aponta para o endereço certo (túnel na máquina, domínio no
  servidor) e se o segredo colado é o **Segredo do Webhook** da
  caixa, não outro token da mesma tela.
- **Dois robôs brigando:** desligue o outro (regra de ouro).

## Arquivos desta pasta

| Arquivo | O que é |
|---|---|
| `windows/1-INSTALAR.bat` … `6-NAO-LIGAR-AUTOMATICO.bat` | Instalador Windows, um clique por passo |
| `windows/abrir-tiktok-motor.ps1` | O que o ícone **TikTok Motor** faz: liga se preciso e abre o painel |
| `windows/gerar-icone.ps1` | Gera o ícone com o símbolo do TikTok na sua máquina (o desenho não precisa viajar no Git) |
| `windows/docker-compose.yml` | Robô + ponte + túnel na máquina de casa |
| `instalar.sh` | Instalador Linux: `--modo maquina` ou `--modo servidor` |
| `docker-compose.maquina.yml` | Robô + ponte + túnel (Linux, casa) |
| `docker-compose.servidor.yml` + `Caddyfile` | Robô + ponte + HTTPS (servidor) |


## Memória do computador

**Modo leve é o padrão:** DM é prioridade; comentários, visto e
solicitações em fundo ficam pausados até ligar **Leituras pesadas**
no painel (comentários no máximo 1 vez por hora pelo TikTok
Studio, sem varrer vídeo). Limites locais: robô/navegador escondido
**0,75 CPU e 1,5 GB**, ponte 512 MB, túnel/atualizador menores.
Atualizar a imagem preserva `.env`, volumes e sessão; para os
limites novos valerem numa instalação antiga, rode o
`2-LIGAR.bat`/`docker compose up -d` uma vez com o compose novo.
O início automático configurado por você continua valendo — ele
liga sozinho, só que leve.
