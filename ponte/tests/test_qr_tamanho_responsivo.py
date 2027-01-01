"""QR de login cabe inteiro na tela: máx. 280px, responsivo, centralizado."""
import pathlib
import re
import unittest

CAIXINHA = pathlib.Path(__file__).resolve().parents[1] / "app" / "caixinha.py"


class QrTamanhoResponsivoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = CAIXINHA.read_text(encoding="utf-8")

    def test_qr_no_maximo_280_e_encolhe_pela_tela(self):
        m = re.search(r"img\.qr \{([^}]*)\}", self.css)
        self.assertIsNotNone(m)
        regra = m.group(1)
        self.assertIn("width:min(280px", regra)
        self.assertIn("100vw", regra)   # encolhe pela largura (celular)
        self.assertIn("100dvh", regra)  # encolhe pela altura (sem cortar)
        self.assertIn("height:auto", regra)
        self.assertIn("margin:12px auto", regra)  # centralizado
        self.assertNotIn("max-width:320px", regra)


if __name__ == "__main__":
    unittest.main()
