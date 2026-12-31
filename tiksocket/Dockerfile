# TikSocket 0.2.0 (commit fixado, sem tag no repositório oficial).
# Imagem base oficial do Playwright, igual à do Dockerfile do projeto.
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

# Patch local (patches/): o submit_code original só procurava o campo do
# código dentro do contêiner detectado a partir do canvas do QR; quando a
# janela de verificação não cobre aquele ponto, nenhum campo era marcado,
# o código era digitado "no vazio", Enter, e a resposta era sucesso sem
# enviar nada (sem erro e sem evento). O patch procura o campo na página
# inteira, confere o valor digitado, espera o botão de confirmação
# habilitar e clica nele dentro do diálogo do código (rótulos pt/en,
# inclusive "Enviar código"/"Próximo passo"/"Avançar"), falha visível
# se não achar campo/botão (Enter nunca é sucesso), aguarda o desfecho
# na tela e devolve a foto com o campo mascarado (prova visual na
# página da ponte, sem vazar nem logar o código).
# A imagem é única: além do TikSocket, leva junto o código da ponte em
# /opt/ponte. No Compose, os dois serviços usam a MESMA imagem (mudando só
# o comando): assim a versão fica em um único lugar (x-images).
COPY tiksocket/patches/ /tmp/patches/
COPY ponte/app /opt/ponte/app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git clone https://github.com/qiyascc/tiksocket /tmp/tiksocket \
    && cd /tmp/tiksocket \
    && git checkout 2d5425c1dee543fe805fbc5488579fec5c3421c6 \
    && git apply /tmp/patches/0001-codigo-verificacao.patch \
    && git apply /tmp/patches/0002-instrumentacao-recarga-sessao.patch \
    && git apply /tmp/patches/0003-envio-dm-sem-typing-lento.patch \
    && git apply /tmp/patches/0004-envio-dm-foco-editor.patch \
    && git apply /tmp/patches/0005-fila-envio-prioridade.patch \
    && git apply /tmp/patches/0006-sessao-nova-contexto-limpo.patch \
    && git apply /tmp/patches/0007-reabre-conversa-no-envio.patch \
    && git apply /tmp/patches/0008-solicitacoes-mensagem-ptbr.patch \
    && git apply /tmp/patches/0009-visto-escrito.patch \
    && git apply /tmp/patches/0010-refresh-inbox-e-notificacao-comentario.patch \
    && git apply /tmp/patches/0011-fecha-aba-video-memoria.patch \
    && git apply /tmp/patches/0012-comentarios-tiktok-studio.patch \
    && git apply /tmp/patches/0013-cpu-leve-sem-midia.patch \
    && git apply /tmp/patches/0014-modo-leve-extremo.patch \
    && pip install --no-cache-dir /tmp/tiksocket \
    && playwright install chromium \
    && rm -rf /tmp/tiksocket /tmp/patches

# Carimbo da versão (mesmo da ponte): workflow passa sha-<commit>;
# o painel mostra esse número no bonequinho de usuário.
ARG BRIDGE_VERSION=dev
ENV TIKSOCKET_HOME=/data \
    TIKSOCKET_HOST=0.0.0.0 \
    TIKSOCKET_PORT=8787 \
    PYTHONUNBUFFERED=1 \
    BRIDGE_VERSION=$BRIDGE_VERSION \
    TIKSOCKET_INSTRUMENTACAO=2026-12-24
LABEL org.opencontainers.image.revision=$BRIDGE_VERSION

VOLUME ["/data"]

EXPOSE 8787 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=4)"

# Log INFO garantido desde a subida (basicConfig force antes do entrypoint,
# sem token/cookie/código) + linha de boot com a instrumentação.
ENTRYPOINT ["python", "-c", "import logging,os,sys; logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(name)s %(message)s',force=True); print('boot: tiksocket instrumentacao='+os.environ.get('TIKSOCKET_INSTRUMENTACAO','?')+' log_level=INFO',flush=True); os.execvp('tiksocket',['tiksocket']+sys.argv[1:])"]
CMD ["serve", "--listen"]
