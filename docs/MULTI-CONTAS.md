# Multi-contas — mesmo robô, mesmo painel

Pedido da Gleice (2026-12-26): múltiplas contas do TikTok, cada uma
separada no seu painel, **sem instalar robô novo por conta** e sem
quebrar a conta atual.

## Como funciona hoje (implementado)

- Um processo só da ponte (`ponte/app/accounts.py`): a conta atual
  sobe como sempre; cada conta ativa cadastrada sobe um serviço
  separado dentro do mesmo processo.
- Cada conta tem, separado de ponta a ponta:
  - **Sessão TikTok própria** (`session_name`; a API do TikSocket já
    é `/api/accounts/{nome}/...`, um navegador escondido por conta);
  - **Caixa/token próprios no ATTO** (identificador + segredo do
    webhook da caixa dela; o webhook é roteado pela assinatura da
    caixa que assinou, nunca pelo cookie do painel);
  - **Banquinho próprio** (`contas/<sessão>/bridge.db` no mesmo
    volume): IDs, conversas, configurações e automática separados;
  - **Escuta + vigia próprios** (SSE e vigia de 60s por conta;
    comentários automáticos ligados no painel de cada conta,
    respondendo direto no TikTok, sem ir para o ATTO);
  - **Painel próprio**: seletor de conta no topo das abas
    (`?conta=<id>`), QR/login, DMs, configurações, eventos e botão
    ligar/desligar daquela conta.
- **Adicionar conta**: Configurações → Contas do TikTok → nome, @,
  identificador e segredo da caixa dela → **Adicionar conta**. Ela
  nasce ativa e o painel dela abre; o QR dela é lido na Principal
  dela. Sem identificador+segredo, nasce só preparada e desligada.
- **Reinício**: contas ativas religam sozinhas (`load_existing`);
  o segredo mora no banquinho dela (e criptografado no cadastro se
  `BRIDGE_MASTER_KEY` estiver definida).
- Uma conta caída/desligada não derruba as outras. **Até 3 contas
  vai bem; mais pesa** (cada uma abre um navegador escondido no
  TikSocket), então o painel limita a **3 contas no total**
  (a Gleice usa 2). Liberar mais é opção de código:
  `BRIDGE_MAX_ACCOUNTS=5` no `.env` (`0` = sem limite).

## Ordem segura para ligar uma conta nova

1. Criar a caixa dela no ATTO e pegar identificador + segredo do
   webhook dela.
2. Desligar qualquer outro robô logado naquela mesma conta (um
   robô logado por conta, nunca dois).
3. Adicionar a conta no painel e ler o QR dela na Principal dela.
4. Provar: DM nova de outra conta chegando com nome/@ na caixa
   dela e resposta pelo ATTO chegando de volta — só então declarar
   funcionando.
5. Só depois ligar automática/comentários dela, se ela mandar.

## O que não fazer

- Não copiar sessão, cookies, caixa, secret ou configurações da
  conta atual para a nova.
- Não logar a mesma conta em dois robôs ao mesmo tempo.
- Não apagar volume/pasta de nenhuma conta (IDs e sessão moram lá).
