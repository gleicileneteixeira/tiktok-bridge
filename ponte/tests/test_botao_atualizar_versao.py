"""Botão Atualizar versão: busca imagem nova, atualiza local
preservando .env/volumes/sessão, falha visível. Sem rede/Docker."""
import http.client
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from app import caixinha as cx  # noqa: E402
from app import updater as up  # noqa: E402
from app.config import Config  # noqa: E402
from app.server import BridgeHTTPServer, render_status_page  # noqa: E402
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402

IMAGES = {"tiksocket": "ghcr.io/x/tiktok-bridge-tiksocket:tag",
          "ponte": "ghcr.io/x/tiktok-bridge-ponte:tag"}


def _inspect(service, image_id):
    return {
        "Id": f"id-{service}", "Name": f"/robo-{service}-1",
        "Image": image_id,
        "Config": {"Image": IMAGES[service],
                   "Env": ["SEGREDO=valor-do-env", "A=1"],
                   "Labels": {"com.docker.compose.project": "robo",
                              "com.docker.compose.service": service},
                   "ExposedPorts": {"8080/tcp": {}}},
        "HostConfig": {"Binds": [f"robo_{service}-data:/data"],
                       "RestartPolicy": {"Name": "unless-stopped"},
                       "PortBindings": {"8080/tcp": [
                           {"HostIp": "127.0.0.1", "HostPort": "8080"}]}},
        "NetworkSettings": {"Networks": {"robo_default": {
            "Aliases": [service]}}},
    }


class FakeDocker:
    def __init__(self, new_ids, fail_create_for=None):
        self.new_ids = new_ids
        self.fail_create_for = fail_create_for
        self.pulled, self.created, self.started = [], [], []
        self.stopped, self.removed = [], []
        self._failed_once = False

    def find_service_container(self, project, service):
        assert project == "robo"
        return _inspect(service, f"sha256:velha-{service}")

    def pull(self, image):
        self.pulled.append(image)

    def inspect_image(self, image):
        service = "tiksocket" if "tiksocket" in image else "ponte"
        return {"Id": self.new_ids[service]}

    def stop(self, ref):
        self.stopped.append(ref)

    def remove(self, ref):
        self.removed.append(ref)

    def create(self, name, payload):
        if (self.fail_create_for and self.fail_create_for in name
                and not self._failed_once
                and "velha" not in payload["Image"]):
            # Falha só na imagem nova; a volta (imagem antiga) passa.
            if payload["Image"] == IMAGES[self.fail_create_for]:
                self._failed_once = True
                raise up.UpdateError("Docker recusou criar")
        self.created.append((name, payload))
        return f"novo-{name}"

    def start(self, ref):
        self.started.append(ref)


class TestMotorAtualizacao(unittest.TestCase):
    def _engine(self, docker):
        tmp = tempfile.mkdtemp()
        return up.UpdateEngine(docker, IMAGES, project="robo",
                               state_path=os.path.join(tmp, "update.json"))

    def test_atualiza_preservando_env_volumes_e_redes(self):
        docker = FakeDocker({"tiksocket": "sha256:nova-t",
                             "ponte": "sha256:nova-p"})
        engine = self._engine(docker)
        state = engine.run()
        self.assertEqual(state["phase"], "done")
        self.assertEqual(docker.pulled,
                         [IMAGES["tiksocket"], IMAGES["ponte"]])
        self.assertEqual([n for n, _ in docker.created],
                         ["robo-tiksocket-1", "robo-ponte-1"])
        for name, payload in docker.created:
            service = "tiksocket" if "tiksocket" in name else "ponte"
            self.assertEqual(payload["Image"], IMAGES[service])
            # .env resolvido e volume (sessão/banquinho) iguais.
            self.assertIn("SEGREDO=valor-do-env", payload["Env"])
            self.assertEqual(payload["HostConfig"]["Binds"],
                             [f"robo_{service}-data:/data"])
            self.assertEqual(
                payload["NetworkingConfig"]["EndpointsConfig"]
                ["robo_default"]["Aliases"], [service])
        self.assertEqual(len(docker.started), 2)
        # Estado persiste para o painel novo mostrar o resultado.
        again = up.UpdateEngine(docker, IMAGES, project="robo",
                                state_path=engine.state_path)
        self.assertEqual(again.status()["phase"], "done")

    def test_ja_na_versao_nova_nao_recria_nada(self):
        docker = FakeDocker({"tiksocket": "sha256:velha-tiksocket",
                             "ponte": "sha256:velha-ponte"})
        state = self._engine(docker).run()
        self.assertEqual(state["phase"], "uptodate")
        self.assertEqual(docker.created, [])
        self.assertEqual(docker.removed, [])

    def test_falha_ao_criar_volta_e_erro_visivel(self):
        docker = FakeDocker({"tiksocket": "sha256:nova-t",
                             "ponte": "sha256:velha-ponte"},
                            fail_create_for="tiksocket")
        state = self._engine(docker).run()
        self.assertEqual(state["phase"], "error")
        self.assertIn("Falhou ao trocar tiksocket", state["message"])
        self.assertIn("Voltei para a versão anterior", state["message"])
        # A volta recriou com a imagem anterior e subiu.
        self.assertEqual(len(docker.created), 1)
        self.assertEqual(len(docker.started), 1)

    def test_pull_falha_nao_mexe_em_nada(self):
        docker = FakeDocker({"tiksocket": "x", "ponte": "y"})
        docker.pull = mock.Mock(side_effect=up.UpdateError("sem internet"))
        state = self._engine(docker).run()
        self.assertEqual(state["phase"], "error")
        self.assertIn("sem internet", state["message"])
        self.assertEqual(docker.removed, [])


class TestBotaoNoPainel(unittest.TestCase):
    def _service(self):
        config = Config({
            "TIKSOCKET_TOKEN": "token-teste",
            "CHATWOOT_URL": "http://127.0.0.1:9",
            "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
            "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
            "BRIDGE_STATUS_TOKEN": "segredo",
            "BRIDGE_HOST": "127.0.0.1", "BRIDGE_PORT": "0",
            "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        })
        tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
        tiktok.login_state.return_value = {
            "state": "open", "profile": {"username": "gleicy.cnh"}}
        service = BridgeService(config, Store(config.sqlite_path),
                                tiktok, chatwoot)
        service.guard.mark_authenticated_read(process="teste")
        self.addCleanup(service.stop)
        return service, tiktok, config

    def test_botao_em_todas_as_abas_e_banner_de_erro(self):
        service, tiktok, _ = self._service()
        with mock.patch.object(up, "update_status", return_value={
                "phase": "error", "message": "sem internet"}):
            principal = render_status_page(
                service, {"state": "open",
                          "profile": {"username": "gleicy.cnh"}}, "")
            self.assertIn("Atualizar versão", principal)
            self.assertEqual(principal.count("action='/atualizar'"), 1)
            self.assertIn("Atualização falhou: sem internet", principal)
            ui = cx.LocalUI(tiktok)
            for aba in ("dms", "configuracoes", "comentarios"):
                page = cx.render_caixinha_page({"aba": [aba]}, service, ui)
                self.assertIn("Atualizar versão", page, aba)
                self.assertEqual(page.count("action='/atualizar'"), 1, aba)
                self.assertIn("Atualização falhou", page, aba)

    def test_sem_atualizador_erro_visivel_explica_primeira_vez(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("UPDATER_URL", None)
            with self.assertRaises(up.UpdateError) as ctx:
                up.start_update()
        self.assertIn("2-LIGAR.bat", str(ctx.exception))

    def test_post_atualizar_autenticado_e_falha_no_banner(self):
        service, _, config = self._service()
        server = BridgeHTTPServer(config, service).build_server()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(headers=None):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", server.server_port, timeout=5)
                conn.request("POST", "/atualizar",
                             body=urllib.parse.urlencode({"voltar": "/"}),
                             headers=headers or {})
                resp = conn.getresponse()
                resp.read()
                out = (resp.status, dict(resp.getheaders()))
                conn.close()
                return out

            status, _ = post()
            self.assertEqual(status, 401)
            with mock.patch.object(
                    up, "start_update",
                    side_effect=up.UpdateError("atualizador fora do ar")):
                status, headers = post(
                    {"Authorization": "Bearer segredo",
                     "Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(status, 303)
            self.assertIn("erro=", headers.get("Location", ""))
            self.assertIn("atualizador", urllib.parse.unquote(
                headers.get("Location", "")))
        finally:
            server.shutdown()
            server.server_close()

    def test_composes_so_atualizador_tem_socket(self):
        for rel in ("instalador/docker-compose.maquina.yml",
                    "instalador/windows/docker-compose.yml",
                    "docker-compose.local.yml"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("atualizador:", text, rel)
            self.assertEqual(text.count("/var/run/docker.sock"), 2, rel)
            self.assertIn("UPDATER_URL: http://atualizador:8090", text, rel)
            self.assertIn("app.updater", text, rel)
            # Atualizador sem porta publicada.
            block = text.split("\n  atualizador:")[1]
            self.assertNotIn("ports:", block.split("\nvolumes:")[0], rel)


if __name__ == "__main__":
    unittest.main()
