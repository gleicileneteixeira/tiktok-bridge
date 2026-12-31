"""Botão "Atualizar versão" do painel: busca imagem nova e atualiza local.

Desenho (por que um serviço separado):
- A ponte NÃO tem acesso ao Docker. Quem atualiza é o serviço
  `atualizador`, que roda ao lado, sem porta publicada, e é o único
  com o socket do Docker montado. A ponte só pede por HTTP interno
  (UPDATER_URL + UPDATER_TOKEN); o painel continua autenticado como
  sempre, e o atualizador só aceita o token interno.
- O atualizador baixa (pull) as imagens novas do repositório
  (GHCR) dos serviços `tiksocket` e `ponte`, compara com a imagem
  que está rodando e, se mudou, recria o contêiner copiando a
  configuração atual inteira (ambiente/.env já resolvido, volumes,
  redes, portas, healthcheck) trocando só a imagem. Volume não é
  apagado: sessão do TikTok e banquinho interno ficam onde estão.
- Se algo falhar no meio, tenta voltar o contêiner para a imagem
  anterior e grava o erro no estado — falha aparece no painel com
  a mensagem, nunca só um botão girando.
- O estado mora num volume próprio do atualizador, então sobrevive
  à recriação da ponte e o painel novo mostra o resultado.
- O próprio atualizador não se recria (ele é quem está executando);
  ele entra na versão nova no próximo `docker compose up -d`
  (2-LIGAR.bat). Ponte e robô, que são o que muda, atualizam aqui.

Sem UPDATER_URL (instalação antiga, ainda sem o serviço), o painel
mostra o botão mesmo assim e o clique responde com o erro visível
explicando a primeira atualização manual. Depois dela, o botão
funciona sozinho.
"""

import copy
import hmac
import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Serviços que o botão atualiza, nesta ordem (robô primeiro, painel
# por último para a tela continuar respondendo o máximo possível).
DEFAULT_SERVICES = ("tiksocket", "ponte")
RUNNING_PHASES = ("checking", "pulling", "updating")


class UpdateError(Exception):
    """Falha de atualização com mensagem pronta para a tela."""


# ---------------------------------------------------------------------
# Cliente do painel (roda na ponte)
# ---------------------------------------------------------------------

_status_cache = {"at": 0.0, "value": None}
_status_lock = threading.Lock()


def _updater_url():
    return (os.environ.get("UPDATER_URL") or "").rstrip("/")


def _updater_token():
    return os.environ.get("UPDATER_TOKEN") or ""


def updater_configured():
    return bool(_updater_url())


def _client_request(method, path, timeout=5):
    url = _updater_url()
    if not url:
        raise UpdateError(
            "O atualizador ainda não está instalado nesta máquina. "
            "Faça esta primeira atualização pelo 2-LIGAR.bat (ou "
            "docker compose up -d) e depois o botão passa a "
            "funcionar sozinho, sem apagar sessão nem dados.")
    req = urllib.request.Request(url + path, method=method)
    if _updater_token():
        req.add_header("Authorization", "Bearer " + _updater_token())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace") or "{}")
        except Exception:  # noqa: BLE001
            payload = {}
        raise UpdateError(payload.get("erro") or
                          f"O atualizador respondeu erro {exc.code}.") from exc
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(
            "Não consegui falar com o atualizador local "
            f"({type(exc).__name__}). Confira se o serviço "
            "'atualizador' está de pé (2-LIGAR.bat) e tente de novo."
        ) from exc


def update_status(force=False):
    """Estado da última atualização (cache curto p/ não pesar a tela)."""
    if not updater_configured():
        return {"phase": "unavailable",
                "message": "Atualizador não instalado nesta máquina "
                           "(primeira atualização pelo 2-LIGAR.bat)."}
    now = time.monotonic()
    with _status_lock:
        if (not force and _status_cache["value"] is not None
                and now - _status_cache["at"] < 5):
            return _status_cache["value"]
    try:
        value = _client_request("GET", "/status", timeout=2)
    except UpdateError as exc:
        value = {"phase": "error", "message": str(exc)}
    with _status_lock:
        _status_cache.update(at=now, value=value)
    return value


def start_update():
    """Pede a atualização. Devolve o estado inicial ou levanta UpdateError."""
    value = _client_request("POST", "/update", timeout=10)
    with _status_lock:
        _status_cache.update(at=time.monotonic(), value=value)
    return value


# ---------------------------------------------------------------------
# Motor de atualização (roda no serviço atualizador)
# ---------------------------------------------------------------------

class DockerClient:
    """API do Docker pelo socket Unix, só stdlib."""

    def __init__(self, socket_path="/var/run/docker.sock"):
        self.socket_path = socket_path

    def request(self, method, path, body=None, timeout=120):
        conn = http.client.HTTPConnection("localhost", timeout=timeout)
        conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.sock.settimeout(timeout)
        conn.sock.connect(self.socket_path)
        payload = None
        headers = {}
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def json(self, method, path, body=None, timeout=120):
        status, raw = self.request(method, path, body, timeout)
        try:
            data = json.loads(raw.decode("utf-8", "replace") or "null")
        except ValueError:
            data = None
        if status >= 400:
            msg = (data or {}).get("message") if isinstance(data, dict) else ""
            raise UpdateError(f"Docker respondeu {status}: {msg or 'sem detalhe'}")
        return data

    def pull(self, image):
        repo, _, tag = image.rpartition(":")
        if not repo:
            repo, tag = image, "latest"
        path = ("/images/create?fromImage=" + urllib.parse.quote(repo)
                + "&tag=" + urllib.parse.quote(tag))
        status, raw = self.request("POST", path, timeout=900)
        if status >= 400:
            raise UpdateError(f"Não consegui baixar {image} (Docker {status}).")
        for line in raw.decode("utf-8", "replace").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and (item.get("error")
                                           or item.get("errorDetail")):
                detail = item.get("error") or str(item.get("errorDetail"))
                raise UpdateError(f"Não consegui baixar {image}: {detail}")

    def inspect_container(self, ref):
        return self.json("GET", "/containers/" + urllib.parse.quote(ref) + "/json")

    def inspect_image(self, ref):
        return self.json("GET", "/images/" + urllib.parse.quote(ref) + "/json")

    def find_service_container(self, project, service):
        filters = {"label": [f"com.docker.compose.project={project}",
                             f"com.docker.compose.service={service}"]}
        path = "/containers/json?all=1&filters=" + urllib.parse.quote(
            json.dumps(filters))
        found = self.json("GET", path) or []
        if not found:
            return None
        return self.inspect_container(found[0]["Id"])

    def stop(self, ref, timeout=20):
        self.request("POST", f"/containers/{ref}/stop?t={timeout}",
                     timeout=timeout + 30)

    def remove(self, ref):
        self.json("DELETE", f"/containers/{ref}?force=1")

    def create(self, name, payload):
        data = self.json("POST", "/containers/create?name="
                         + urllib.parse.quote(name), payload)
        return data["Id"]

    def start(self, ref):
        self.request("POST", f"/containers/{ref}/start")


def recreate_payload(inspect, new_image):
    """Payload de criação copiando o contêiner atual, só trocando a imagem.

    Ambiente (o .env já resolvido pelo compose), volumes/mounts
    (sessão + banquinho), portas, redes e healthcheck vão iguais.
    """
    config = copy.deepcopy(inspect.get("Config") or {})
    config["Image"] = new_image
    # BRIDGE_VERSION é carimbo da imagem (qual versão está rodando,
    # mostrado no bonequinho do painel): NÃO copiar do contêiner
    # antigo, senão a versão nova continuaria se dizendo a antiga.
    # Sem ele no ambiente criado, vale o carimbo da imagem nova.
    if config.get("Env"):
        config["Env"] = [item for item in config["Env"]
                         if not str(item).startswith("BRIDGE_VERSION=")]
    for key in ("Hostname", "Domainname", "AttachStdin", "AttachStdout",
                "AttachStderr", "Tty", "OpenStdin", "StdinOnce"):
        config.pop(key, None)
    host = copy.deepcopy(inspect.get("HostConfig") or {})
    host.pop("ContainerIDFile", None)
    # Modo leve: atualizar não pode voltar ao limite antigo de CPU.
    if host.get("NanoCpus"):
        host["NanoCpus"] = min(int(host["NanoCpus"]), 750_000_000)
    endpoints = {}
    for net_name, net in ((inspect.get("NetworkSettings") or {})
                          .get("Networks") or {}).items():
        endpoints[net_name] = {"Aliases": list(net.get("Aliases") or [])}
    payload = dict(config)
    payload["HostConfig"] = host
    if endpoints:
        payload["NetworkingConfig"] = {"EndpointsConfig": endpoints}
    return payload


class UpdateEngine:
    def __init__(self, docker, images, project=None, state_path=None,
                 clock=time.time):
        self.docker = docker
        self.images = dict(images)  # serviço -> imagem (repo:tag)
        self.project = project or ""
        self.state_path = state_path
        self.clock = clock
        self._lock = threading.Lock()
        self.state = self._load_state()

    # -- estado persistido -------------------------------------------
    def _load_state(self):
        if self.state_path:
            try:
                with open(self.state_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and data.get("phase"):
                    if data["phase"] in RUNNING_PHASES:
                        data["phase"] = "error"
                        data["message"] = (
                            "A atualização foi interrompida (o "
                            "atualizador reiniciou no meio). Nada foi "
                            "apagado; toque em Atualizar versão de novo.")
                    return data
            except (OSError, ValueError):
                pass
        return {"phase": "idle", "message": "Nenhuma atualização ainda.",
                "log": [], "updated_at": None}

    def _save(self):
        self.state["updated_at"] = self.clock()
        if not self.state_path:
            return
        try:
            os.makedirs(os.path.dirname(self.state_path) or ".",
                        exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.state, fh, ensure_ascii=False)
            os.replace(tmp, self.state_path)
        except OSError:
            pass  # estado em memória continua valendo para a tela

    def _set(self, phase, message):
        self.state["phase"] = phase
        self.state["message"] = message
        self.state.setdefault("log", []).append(message)
        self.state["log"] = self.state["log"][-30:]
        self._save()

    def status(self):
        return dict(self.state)

    # -- atualização ---------------------------------------------------
    def _project(self):
        if self.project:
            return self.project
        # O próprio contêiner carrega o rótulo do projeto do compose.
        own = self.docker.inspect_container(socket.gethostname())
        labels = (own.get("Config") or {}).get("Labels") or {}
        project = labels.get("com.docker.compose.project") or ""
        if not project:
            raise UpdateError(
                "Não identifiquei o projeto do Docker Compose para "
                "atualizar só os contêineres certos. Nada foi mexido.")
        self.project = project
        return project

    def run(self):
        with self._lock:
            if self.state["phase"] in RUNNING_PHASES:
                raise UpdateError("Já há uma atualização em andamento.")
            self.state["log"] = []
            try:
                self._run_locked()
            except UpdateError as exc:
                self._set("error", str(exc))
            except Exception as exc:  # noqa: BLE001
                self._set("error",
                          "Falha inesperada ao atualizar: "
                          f"{type(exc).__name__}: {exc}. Nada foi "
                          "apagado; a sessão e os dados continuam.")
            return self.status()

    def start_async(self):
        with self._lock:
            running = self.state["phase"] in RUNNING_PHASES
        if running:
            raise UpdateError("Já há uma atualização em andamento.")
        # Marca já, para o painel mostrar andamento sem esperar a thread.
        self._set("checking", "Procurando versão nova no repositório…")
        threading.Thread(target=self._run_from_marked, daemon=True,
                         name="atualizar-versao").start()
        return self.status()

    def _run_from_marked(self):
        with self._lock:
            try:
                self._run_locked()
            except UpdateError as exc:
                self._set("error", str(exc))
            except Exception as exc:  # noqa: BLE001
                self._set("error",
                          "Falha inesperada ao atualizar: "
                          f"{type(exc).__name__}: {exc}. Nada foi "
                          "apagado; a sessão e os dados continuam.")

    def _run_locked(self):
        project = self._project()
        containers = {}
        for service in DEFAULT_SERVICES:
            if service not in self.images:
                continue
            found = self.docker.find_service_container(project, service)
            if not found:
                raise UpdateError(
                    f"Não achei o contêiner '{service}' do projeto "
                    f"'{project}'. Nada foi mexido.")
            containers[service] = found

        changed = []
        for service, inspect in containers.items():
            image = self.images[service]
            self._set("pulling", f"Baixando a imagem nova de {service}…")
            self.docker.pull(image)
            new_id = (self.docker.inspect_image(image) or {}).get("Id")
            if new_id and new_id != inspect.get("Image"):
                changed.append(service)

        if not changed:
            self._set("uptodate",
                      "Você já está na versão mais nova. Nada precisou "
                      "ser trocado, sessão e dados intactos.")
            return

        for service in DEFAULT_SERVICES:
            if service not in changed:
                continue
            self._recreate(service, containers[service],
                           self.images[service])
        self._set("done",
                  "Versão nova instalada (" + ", ".join(changed) +
                  "). Sessão, .env e dados preservados — se a tela "
                  "piscar, atualize a página.")

    def _recreate(self, service, inspect, new_image):
        name = (inspect.get("Name") or "").lstrip("/")
        old_image = (inspect.get("Config") or {}).get("Image") or ""
        self._set("updating",
                  f"Trocando {service} para a versão nova "
                  "(volumes e ambiente iguais)…")
        payload = recreate_payload(inspect, new_image)
        self.docker.stop(inspect["Id"])
        self.docker.remove(inspect["Id"])
        try:
            new_id = self.docker.create(name, payload)
            self.docker.start(new_id)
        except Exception as exc:  # noqa: BLE001
            # Volta: recria com a imagem anterior, mesma configuração.
            try:
                rollback = recreate_payload(inspect, old_image)
                back_id = self.docker.create(name, rollback)
                self.docker.start(back_id)
                note = "Voltei para a versão anterior, que está de pé."
            except Exception as back_exc:  # noqa: BLE001
                note = ("E a volta também falhou "
                        f"({type(back_exc).__name__}); suba de novo "
                        "pelo 2-LIGAR.bat — os volumes não foram "
                        "apagados.")
            raise UpdateError(
                f"Falhou ao trocar {service}: {exc}. {note}") from exc


# ---------------------------------------------------------------------
# Servidor do atualizador (sem porta publicada; só rede interna)
# ---------------------------------------------------------------------

def make_handler(engine, token):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # noqa: D102
            pass

        def _send(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            if not token:
                return False
            given = self.headers.get("Authorization", "")
            given = given.removeprefix("Bearer ").strip()
            return bool(given) and hmac.compare_digest(given, token)

        def do_GET(self):  # noqa: N802
            if not self._authorized():
                self._send(401, {"erro": "não autorizado"})
                return
            if self.path == "/status":
                self._send(200, engine.status())
                return
            self._send(404, {"erro": "não encontrado"})

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if not self._authorized():
                self._send(401, {"erro": "não autorizado"})
                return
            if self.path != "/update":
                self._send(404, {"erro": "não encontrado"})
                return
            try:
                self._send(202, engine.start_async())
            except UpdateError as exc:
                self._send(409, {"erro": str(exc)})

    return Handler


def main():
    tag = os.environ.get("IMAGE_TAG") or "fix-status-conexao-real"
    owner = os.environ.get("IMAGE_OWNER") or "gleicileneteixeira"
    images = {
        "tiksocket": os.environ.get(
            "UPDATER_IMAGE_TIKSOCKET",
            f"ghcr.io/{owner}/tiktok-bridge-tiksocket:{tag}"),
        "ponte": os.environ.get(
            "UPDATER_IMAGE_PONTE",
            f"ghcr.io/{owner}/tiktok-bridge-ponte:{tag}"),
    }
    engine = UpdateEngine(
        DockerClient(os.environ.get("DOCKER_SOCKET",
                                    "/var/run/docker.sock")),
        images,
        project=os.environ.get("COMPOSE_PROJECT_NAME") or "",
        state_path=os.environ.get("UPDATER_STATE_PATH",
                                  "/state/update.json"),
    )
    port = int(os.environ.get("UPDATER_PORT", "8090"))
    server = ThreadingHTTPServer(("0.0.0.0", port),
                                 make_handler(engine, _updater_token()))
    server.daemon_threads = True
    print(f"Atualizador ouvindo em 0.0.0.0:{port} (só rede interna)",
          flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
