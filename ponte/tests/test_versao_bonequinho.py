"""Git, versão/atualização e documentação dentro do bonequinho de
usuário, com Atualizar versão logo abaixo da versão. Sem rede."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from app import caixinha as cx  # noqa: E402
from app import updater as up  # noqa: E402


class TestVersaoAtual(unittest.TestCase):
    def test_carimbo_da_imagem_vira_sha_curto(self):
        self.assertEqual(
            cx.current_version(
                {"BRIDGE_VERSION": "sha-754fa68fff77a61ddf4f80115b"}),
            "sha-754fa68")
        self.assertEqual(
            cx.current_version({"BRIDGE_VERSION": "sha-754fa68"}),
            "sha-754fa68")

    def test_sem_carimbo_nao_inventa(self):
        self.assertIsNone(cx.current_version({}))
        self.assertIsNone(cx.current_version({"BRIDGE_VERSION": "dev"}))
        self.assertIsNone(cx.current_version(
            {"BRIDGE_VERSION": "dev", "IMAGE_TAG": "fix-status-conexao-real"}))
        # Tag sha- no ambiente (stack fixada) ainda identifica.
        self.assertEqual(
            cx.current_version({"IMAGE_TAG": "sha-0d64cf9"}), "sha-0d64cf9")
        # Valor estranho nunca vai para a tela como versão.
        self.assertIsNone(cx.current_version(
            {"BRIDGE_VERSION": "<script>alert(1)</script>"}))


class TestBonequinho(unittest.TestCase):
    def _menu(self, env, allow_change=True):
        with mock.patch.dict(os.environ, env, clear=False):
            for key in ("BRIDGE_VERSION", "IMAGE_TAG"):
                if key not in env:
                    os.environ.pop(key, None)
            with mock.patch.object(up, "update_status", return_value={
                    "phase": "idle", "message": ""}):
                return cx._user_menu_html("/caixinha?aba=fluxo",
                                          allow_change=allow_change)

    def test_versao_e_atualizar_logo_abaixo_dela(self):
        menu = self._menu({"BRIDGE_VERSION": "sha-754fa68fff77"})
        self.assertIn("Versão atual:", menu)
        self.assertIn("<strong>sha-754fa68</strong>", menu)
        # Atualizar logo abaixo da versão, antes de trocar senha/sair.
        self.assertLess(menu.index("Versão atual:"),
                        menu.index("⬆ Atualizar versão"))
        self.assertLess(menu.index("⬆ Atualizar versão"),
                        menu.index("Trocar senha do painel"))
        self.assertIn("action='/atualizar'", menu)
        self.assertIn("value='/caixinha?aba=fluxo'", menu)
        # Git antes da atualização e documentação depois dela,
        # tudo dentro do mesmo bonequinho.
        self.assertIn(cx.GITHUB_REPO_URL, menu)
        self.assertIn("href='/caixinha/documentacao'", menu)
        self.assertLess(menu.index(cx.GITHUB_REPO_URL),
                        menu.index("⬆ Atualizar versão"))
        self.assertLess(menu.index("⬆ Atualizar versão"),
                        menu.index("href='/caixinha/documentacao'"))

    def test_sem_versao_diz_que_nao_sabe_e_ainda_atualiza(self):
        menu = self._menu({})
        self.assertIn("não identificada nesta instalação", menu)
        self.assertIn("⬆ Atualizar versão", menu)
        self.assertLess(menu.index("Versão atual:"),
                        menu.index("⬆ Atualizar versão"))

    def test_caixinha_avulsa_tambem_mostra_versao(self):
        menu = self._menu({"BRIDGE_VERSION": "sha-754fa68"},
                          allow_change=False)
        self.assertIn("sha-754fa68", menu)
        self.assertIn(cx.GITHUB_REPO_URL, menu)
        self.assertIn("⬆ Atualizar versão", menu)
        self.assertIn("href='/caixinha/documentacao'", menu)
        self.assertIn("Sair do painel", menu)


class TestCarimboNaoPrendeNaAtualizacao(unittest.TestCase):
    def test_recriar_nao_copia_versao_antiga(self):
        inspect = {
            "Name": "/robo-ponte-1",
            "Config": {"Image": "ghcr.io/x/ponte:tag",
                       "Env": ["BRIDGE_VERSION=sha-antiga1", "A=1",
                               "SEGREDO=valor-do-env"]},
            "HostConfig": {"Binds": ["robo_ponte-data:/data"]},
            "NetworkSettings": {"Networks": {}},
        }
        payload = up.recreate_payload(inspect, "ghcr.io/x/ponte:nova")
        # Sem a versão antiga no ambiente: vale o carimbo da imagem
        # nova. O resto do ambiente continua igual.
        self.assertNotIn("BRIDGE_VERSION=sha-antiga1", payload["Env"])
        self.assertIn("A=1", payload["Env"])
        self.assertIn("SEGREDO=valor-do-env", payload["Env"])

    def test_montagem_carimba_as_duas_imagens(self):
        for rel in ("ponte/Dockerfile", "tiksocket/Dockerfile"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("ARG BRIDGE_VERSION=dev", text, rel)
            self.assertIn("BRIDGE_VERSION=$BRIDGE_VERSION", text, rel)
        with open(os.path.join(ROOT, ".github/workflows/build-images.yml"),
                  encoding="utf-8") as fh:
            workflow = fh.read()
        self.assertEqual(
            workflow.count("BRIDGE_VERSION=sha-${{ github.sha }}"), 2)


if __name__ == "__main__":
    unittest.main()
