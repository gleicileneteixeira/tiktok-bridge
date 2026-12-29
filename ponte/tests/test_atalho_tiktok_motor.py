"""Ícone "TikTok Motor" na área de trabalho (Windows).

Um clique liga o robô se estiver desligado e abre o painel; se já
estiver ligado, só abre. Ícone com o símbolo real do TikTok (mesmo
desenho oficial do painel, _TIKTOK_PATH), gerado na máquina por
script de texto — o .ico binário não precisa viajar no Git.

Sem rede, sem Docker e sem Windows: prova a estrutura dos scripts,
a ordem das conferências e que o desenho é o oficial.
"""
import re
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
WIN = RAIZ / "instalador" / "windows"


def ler(nome):
    return (WIN / nome).read_text()


class AtalhoTest(unittest.TestCase):
    def test_nome_exato_tiktok_motor_sem_duplicar(self):
        criar = ler("criar-atalho.ps1")
        self.assertIn("'TikTok Motor.lnk'", criar)
        self.assertNotIn("'Motor TikTok.lnk')\n$lnk", criar)
        # Atalhos antigos são removidos: fica só o TikTok Motor.
        self.assertIn("'Robo TikTok.lnk'", criar)
        self.assertIn("'Motor TikTok.lnk'", criar)
        self.assertIn("Remove-Item", criar)
        # Alvo é o abrir-painel (que liga se preciso) e usa o ícone.
        self.assertIn("'4-ABRIR-PAINEL.bat'", criar)
        self.assertIn("IconLocation", criar)
        self.assertIn("gerar-icone.ps1", criar)

    def test_instalador_cria_atalho_e_automatico_mesmo_nome(self):
        self.assertIn("criar-atalho.ps1", ler("1-INSTALAR.bat"))
        self.assertIn("TikTok Motor", ler("1-INSTALAR.bat"))
        automatico = ler("ligar-automatico.ps1")
        self.assertIn("'TikTok Motor.lnk'", automatico)
        self.assertIn("gerar-icone.ps1", automatico)


class IconeTest(unittest.TestCase):
    def test_simbolo_real_do_painel_nao_nota_generica(self):
        gerar = ler("gerar-icone.ps1")
        painel = (RAIZ / "ponte" / "app" / "caixinha.py").read_text()
        # O caminho oficial do painel aparece no script do ícone.
        caminho = re.search(r'_TIKTOK_PATH = \(\s*"([^"]+)"', painel).group(1)
        self.assertIn(caminho.strip(), gerar)
        self.assertIn("_TIKTOK_PATH", gerar)
        # Branco sobre ciano/vermelho deslocados, fundo preto.
        self.assertIn("37, 244, 238", gerar)    # #25F4EE
        self.assertIn("254, 44, 85", gerar)     # #FE2C55
        self.assertIn("Color]::White", gerar)
        self.assertIn("Desenhar-Simbolo $g -7 7", gerar)
        self.assertIn("Desenhar-Simbolo $g 7 -7", gerar)
        self.assertIn("Desenhar-Simbolo $g 0 0", gerar)
        # Pontos achatados do caminho oficial (quadro 256x256).
        pontos = re.findall(r'"(\d+\.\d+,\d+\.\d+(?: \d+\.\d+,\d+\.\d+)*)",?',
                            gerar)
        total = sum(len(p.split()) for p in pontos)
        self.assertGreater(total, 80)

    def test_ico_geravel_sem_binario_no_git(self):
        gerar = ler("gerar-icone.ps1")
        for tamanho in ("16", "32", "48", "64", "128", "256"):
            self.assertIn(tamanho, gerar)
        self.assertIn("ImageFormat]::Png", gerar)
        self.assertIn("BinaryWriter", gerar)
        self.assertIn("[uint16]1", gerar)       # tipo 1 = ícone
        self.assertIn("robo-tiktok.ico", gerar)  # nasce na máquina


class AbrirTest(unittest.TestCase):
    def test_ja_ligado_so_abre_rapido(self):
        abrir = ler("abrir-tiktok-motor.ps1")
        # Conferir a saúde vem antes de qualquer compose up.
        self.assertLess(abrir.index("Painel-Respondendo) {"),
                        abrir.index("docker compose up -d"))
        self.assertIn("http://127.0.0.1:8080/health", abrir)
        self.assertIn("http://localhost:8080/", abrir)
        self.assertIn("usuario e senha", abrir)

    def test_desligado_confere_docker_liga_e_espera(self):
        abrir = ler("abrir-tiktok-motor.ps1")
        self.assertIn("Get-Command docker", abrir)
        self.assertIn("Docker Desktop.exe", abrir)
        self.assertIn("docker info", abrir)
        self.assertIn("docker compose up -d", abrir)
        # Espera com limite, mensagens simples, erro visível.
        self.assertIn("$limiteDocker = 120", abrir)
        self.assertIn("$limitePainel = 180", abrir)
        self.assertIn("docker compose ps", abrir)
        self.assertIn("tire um print", abrir.lower())
        self.assertIn("COLE_AQUI", abrir)
        self.assertIn("1-INSTALAR.bat", abrir)

    def test_nada_apagado_nem_volume_mexido(self):
        abrir = ler("abrir-tiktok-motor.ps1")
        for proibido in ("compose down", "volume rm", "Remove-Item",
                         "-v", "prune"):
            self.assertNotIn(proibido, abrir)

    def test_bat_chama_script_e_erro_fica_visivel(self):
        bat = ler("4-ABRIR-PAINEL.bat")
        self.assertIn("abrir-tiktok-motor.ps1", bat)
        self.assertIn("title TikTok Motor", bat)
        self.assertIn("if errorlevel 1 pause", bat)
        self.assertNotIn("start http://localhost:8080/", bat)


class GuiaTest(unittest.TestCase):
    def test_guia_explica_icone(self):
        guia = (RAIZ / "instalador" / "LEIA-ME.md").read_text()
        for trecho in ("TikTok Motor", "Fechar a aba do painel não "
                       "desliga o robô", "3-DESLIGAR.bat",
                       "desligou o computador"):
            self.assertIn(trecho, guia)


if __name__ == "__main__":
    unittest.main()
