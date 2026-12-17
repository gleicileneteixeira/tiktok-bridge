# TikSocket 0.2.0 (commit fixado, sem tag no repositório oficial).
# Imagem base oficial do Playwright, igual à do Dockerfile do projeto.
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

# Patch local (patches/): o submit_code original só procurava o campo do
# código dentro do contêiner detectado a partir do canvas do QR; quando a
# janela de verificação não cobre aquele ponto, nenhum campo era marcado,
# o código era digitado "no vazio", Enter, e a resposta era sucesso sem
# enviar nada (sem erro e sem evento). O patch procura o campo na página
# inteira, confere o valor digitado, clica no botão em pt/en, falha
# visível se não achar/digitar e devolve a foto da tela com o código
# digitado (prova visual na página da ponte, sem log do código).
COPY patches/ /tmp/patches/

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git clone https://github.com/qiyascc/tiksocket /tmp/tiksocket \
    && cd /tmp/tiksocket \
    && git checkout 2d5425c1dee543fe805fbc5488579fec5c3421c6 \
    && git apply /tmp/patches/0001-codigo-verificacao.patch \
    && pip install --no-cache-dir /tmp/tiksocket \
    && playwright install chromium \
    && rm -rf /tmp/tiksocket /tmp/patches

ENV TIKSOCKET_HOME=/data \
    TIKSOCKET_HOST=0.0.0.0 \
    TIKSOCKET_PORT=8787

VOLUME ["/data"]

EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=4)"

ENTRYPOINT ["tiksocket"]
CMD ["serve", "--listen"]
