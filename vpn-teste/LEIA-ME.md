# Teste: VPN só no robô (Brasil, IP fixo)

Pacote de **teste**, sem mexer na produção nem no robô de casa.
Desenho aprovado pela Gleice em 2026-12-26.

## Como fica

- Só o contêiner do robô (TikSocket) sai pela VPN: ele compartilha a
  rede do contêiner `vpn` e não tem rede própria.
- Ponte, ATTO e o resto da VPS continuam saindo como hoje.
- **Trava anti-vazamento:** se a VPN cair, o robô fica sem internet.
  Nunca sai pelo IP da VPS (Bavária).
- A saída tem que ser **brasileira e de IP fixo** (servidor WireGuard
  no Brasil, IP dedicado). VPN comum de datacenter o TikTok também
  estranha — conferir o IP real antes de pagar/login.
- O campo `proxy_url` guardado no banco da ponte continua sem uso:
  a saída aqui é pela rede (mais forte que proxy no navegador, vale
  para tudo que o robô faz, não só a página).
- Junto vai a vigia sem aba: a ponte resincroniza sozinha a cada 60s,
  sem depender de aba/painel aberto.

## Ordem segura (plano aprovado)

1. Robô de casa continua ligado — é a volta.
2. Subir esta stack de teste **sem login** no TikTok:
   `docker compose -f docker-compose.vpn-teste.yml up -d`
   (preencher antes o `.env` da pasta de teste com `VPN_WG_*` e
   segredos de teste; ver `.env.example`).
3. Provar a saída: `./vpn-teste/conferir-saida.sh`
   — IP brasileiro; com `VPN_EXPECTED_IP` definido, IP fixo travado.
4. Provar a trava: derrubar a VPN (`stop vpn`) e conferir de novo —
   tem que ficar sem saída. Se aparecer o IP da VPS, parar tudo.
5. Só então, com o robô de casa desligado (um robô logado por vez),
   **uma** tentativa de login. Aviso de conta em risco = parar.
6. Provar DM ida e volta, fechar a aba e provar de novo, reiniciar o
   contêiner e provar que volta sozinho.
7. Só depois o servidor vira o robô oficial.

## O que falta para rodar de verdade

- Escolher/contratar a VPN brasileira de IP fixo e preencher
  `VPN_WG_*` no `.env` de teste (nada comprado até aqui).
- Subir na VPS em pasta separada e rodar os passos 3–4.
- Nada disto foi testado com TikTok/ATTO reais ainda.
