FROM python:3.12-slim

WORKDIR /app
COPY app ./app
RUN python -m py_compile app/*.py

# Carimbo da versão: o workflow passa sha-<commit> na montagem e o
# painel mostra esse número no bonequinho de usuário. Montagem
# manual sem o argumento fica "dev" e o painel diz que não sabe.
ARG BRIDGE_VERSION=dev
ENV PYTHONUNBUFFERED=1 \
    BRIDGE_VERSION=$BRIDGE_VERSION
LABEL org.opencontainers.image.revision=$BRIDGE_VERSION

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"

CMD ["python", "-m", "app"]
