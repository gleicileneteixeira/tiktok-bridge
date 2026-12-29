"""Autoinstalador (instalador/): máquina ou servidor, sem segredos.

Prova, sem rede e sem Docker:
- os arquivos do instalador existem (Windows, Linux, composes, guia);
- nenhum segredo gravado: só placeholders COLE_AQUI e variáveis;
- instalar.sh --sem-subir gera .env válido (chaves novas, permissão
  600, Fernet de 44 caracteres) nos dois modos;
- rodar de novo preserva o .env existente (reinstalar não apaga);
- modo servidor sem domínio e sem --sem-subir recusa com erro visível.
"""
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
INST = RAIZ / "instalador"


def rodar(*args):
    return subprocess.run(
        ["bash", str(INST / "instalar.sh"), *args],
        capture_output=True, text=True, timeout=60,
    )


def ler_env(pasta):
    valores = {}
    for linha in (Path(pasta) / ".env").read_text().splitlines():
        if "=" in linha and not linha.startswith("#"):
            chave, valor = linha.split("=", 1)
            valores[chave] = valor
    return valores


class ArquivosTest(unittest.TestCase):
    def test_arquivos_existem(self):
        esperados = [
            "LEIA-ME.md", "instalar.sh", "Caddyfile",
            "docker-compose.maquina.yml", "docker-compose.servidor.yml",
            "windows/1-INSTALAR.bat", "windows/2-LIGAR.bat",
            "windows/3-DESLIGAR.bat", "windows/4-ABRIR-PAINEL.bat",
            "windows/5-LIGAR-AUTOMATICO.bat",
            "windows/6-NAO-LIGAR-AUTOMATICO.bat",
            "windows/iniciar-automatico.bat",
            "windows/gerar-env.ps1", "windows/criar-atalho.ps1",
            "windows/ligar-automatico.ps1",
            "windows/abrir-tiktok-motor.ps1",
            "windows/gerar-icone.ps1",
            "windows/docker-compose.yml",
            # robo-tiktok.ico NÃO é exigido: é binário, não viaja no
            # Git; nasce na máquina por gerar-icone.ps1.
        ]
        for nome in esperados:
            self.assertTrue((INST / nome).is_file(), nome)
        self.assertTrue(os.access(INST / "instalar.sh", os.X_OK))

    def test_sem_segredos_gravados(self):
        # Token hex de 64, Fernet solto ou token= com valor: proibido.
        padroes = [
            re.compile(r"\b[0-9a-f]{64}\b"),
            re.compile(r"token=[0-9a-fA-F]{16,}"),
            re.compile(r"(SECRET|TOKEN|KEY)\s*[:=]\s*(?!\$\{|COLE_AQUI|\"\"|\s*$)[A-Za-z0-9_\-]{20,}"),
        ]
        for caminho in INST.rglob("*"):
            if not caminho.is_file() or caminho.suffix == ".ico":
                continue
            texto = caminho.read_text(errors="ignore")
            for padrao in padroes:
                self.assertIsNone(padrao.search(texto),
                                  f"{caminho.name}: {padrao.pattern}")
        self.assertFalse((INST / ".env").exists())
        self.assertFalse((INST / "windows" / ".env").exists())

    def test_composes_so_dm_e_limite_3(self):
        for nome in ("docker-compose.maquina.yml",
                     "docker-compose.servidor.yml",
                     "windows/docker-compose.yml"):
            texto = (INST / nome).read_text()
            self.assertIn('COMMENTS_ENABLED: "false"', texto, nome)
            self.assertIn("BRIDGE_MAX_ACCOUNTS", texto, nome)
            self.assertIn("ponte-data:/data", texto, nome)
        maquina = (INST / "docker-compose.maquina.yml").read_text()
        self.assertIn("127.0.0.1:8080:8080", maquina)  # nada aberto
        servidor = (INST / "docker-compose.servidor.yml").read_text()
        self.assertNotIn('"127.0.0.1:8080:8080"', servidor)  # Caddy expõe
        self.assertIn('"443:443"', servidor)

    def test_guia_explica_maquina_servidor_e_prova(self):
        guia = (INST / "LEIA-ME.md").read_text()
        for trecho in ("1-INSTALAR.bat", "--modo maquina",
                       "--modo servidor", "Um robô só logado",
                       "formatou", "nome e @", "COLE_AQUI"):
            self.assertIn(trecho, guia)


class InstalarShTest(unittest.TestCase):
    def test_maquina_gera_env_valido(self):
        with tempfile.TemporaryDirectory() as pasta:
            r = rodar("--modo", "maquina", "--pasta", pasta, "--sem-subir")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((Path(pasta) / "docker-compose.yml").is_file())
            env = ler_env(pasta)
            self.assertEqual(env["CHATWOOT_INBOX_IDENTIFIER"], "COLE_AQUI")
            self.assertEqual(env["CHATWOOT_WEBHOOK_SECRET"], "COLE_AQUI")
            self.assertEqual(env["CLOUDFLARE_TUNNEL_TOKEN"], "COLE_AQUI")
            for chave in ("TIKSOCKET_TOKEN", "BRIDGE_STATUS_TOKEN",
                          "BRIDGE_MASTER_KEY"):
                self.assertRegex(env[chave], r"^[0-9a-f]{64}$", chave)
            self.assertEqual(len(env["TIKSOCKET_KEY"]), 44)
            self.assertTrue(env["TIKSOCKET_KEY"].endswith("="))
            self.assertEqual(env["BRIDGE_MAX_ACCOUNTS"], "3")
            self.assertEqual(env["AUTO_MESSAGE_ENABLED"], "")
            modo = stat.S_IMODE(os.stat(Path(pasta) / ".env").st_mode)
            self.assertEqual(modo, 0o600)

    def test_servidor_gera_env_com_dominio(self):
        with tempfile.TemporaryDirectory() as pasta:
            r = rodar("--modo", "servidor", "--pasta", pasta,
                      "--dominio", "tiktok-ponte.exemplo.com.br",
                      "--sem-subir")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((Path(pasta) / "Caddyfile").is_file())
            env = ler_env(pasta)
            self.assertEqual(env["BRIDGE_HOSTNAME"],
                             "tiktok-ponte.exemplo.com.br")
            self.assertNotIn("CLOUDFLARE_TUNNEL_TOKEN", env)

    def test_reinstalar_preserva_env(self):
        with tempfile.TemporaryDirectory() as pasta:
            rodar("--modo", "maquina", "--pasta", pasta, "--sem-subir")
            antes = (Path(pasta) / ".env").read_text()
            r = rodar("--modo", "maquina", "--pasta", pasta, "--sem-subir")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((Path(pasta) / ".env").read_text(), antes)
            self.assertIn("Não vou apagar nada", r.stdout)

    def test_servidor_sem_dominio_recusa(self):
        with tempfile.TemporaryDirectory() as pasta:
            r = rodar("--modo", "servidor", "--pasta", pasta)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("domínio", r.stderr)

    def test_modo_invalido_recusa(self):
        r = rodar("--modo", "lua")
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
