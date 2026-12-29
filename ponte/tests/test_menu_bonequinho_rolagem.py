"""Menu do bonequinho de usuário com rolagem própria.

Print da Gleice (2026-12-28 23:09 -03): o menu aberto passava da
tela e não tinha barra de rolagem — ela precisava minimizar/diminuir
o zoom para alcançar o fim (trocar senha/Sair). O menu tem que caber
na altura da tela descontando o topo, rolar por dentro com barra
visível e manter todos os itens alcançáveis. Sem rede.
"""
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import caixinha as cx  # noqa: E402
from app import updater as up  # noqa: E402


def _rule(css, selector):
    """Corpo da primeira regra CSS do seletor exato."""
    match = re.search(
        re.escape(selector) + r"(?:\s*,[^{]*)?\s*\{([^}]*)\}", css)
    assert match, f"regra {selector} não encontrada"
    return match.group(1)


class TestMenuBonequinhoRolagem(unittest.TestCase):
    def test_menu_cabe_na_tela_e_roda_por_dentro(self):
        panel = _rule(cx._STYLE, ".user-panel")
        # Altura máxima da tela descontando topo/botão Usuário,
        # com reserva para navegador sem dvh.
        self.assertIn("max-height:calc(100vh - 96px)", panel)
        self.assertIn("max-height:max(160px,calc(100dvh - 96px))", panel)
        # Rolagem própria: roda/toque rolam só o menu, sem a
        # página atrás, e a barra não some nem muda a largura.
        self.assertIn("overflow-y:auto", panel)
        self.assertIn("overscroll-behavior:contain", panel)
        self.assertIn("-webkit-overflow-scrolling:touch", panel)
        self.assertIn("touch-action:pan-y", panel)
        self.assertIn("scrollbar-gutter:stable", panel)
        # Largura responsiva: nunca passa da tela estreita.
        self.assertIn("width:min(340px,calc(100vw - 24px))", panel)

    def test_barra_de_rolagem_visivel_no_tema(self):
        self.assertIn("scrollbar-width:thin", cx._STYLE)
        self.assertIn("scrollbar-color:var(--violet)", cx._STYLE)
        thumb = _rule(cx._STYLE, ".user-panel::-webkit-scrollbar-thumb")
        # As outras caixas que já rolavam ganham a mesma barra.
        for selector in (".chat-list", ".msgs", ".log-wrap",
                         ".popup-inbox", ".popup-msg"):
            self.assertIn(selector + "::-webkit-scrollbar-thumb",
                          cx._STYLE)
        self.assertIn("width:10px", _rule(
            cx._STYLE, ".user-panel::-webkit-scrollbar"))
        self.assertIn("var(--violet)", thumb)

    def test_tela_estreita_desconta_topo_mais_alto(self):
        # No celular o topo quebra em duas linhas: o menu desconta
        # mais altura e usa quase toda a largura, sem cortar campo.
        media = re.search(
            r"@media \(max-width:900px\) \{\s*\.user-panel \{([^}]*)\}",
            cx._STYLE)
        self.assertIsNotNone(media)
        body = media.group(1)
        self.assertIn("width:min(340px,calc(100vw - 20px))", body)
        self.assertIn("max-height:max(160px,calc(100dvh - 168px))", body)

    def test_outras_caixas_rolaveis_nao_passam_da_tela(self):
        # Mesmo defeito nas caixas de altura fixa: nunca mais altas
        # que a tela, e a roda dentro delas não rola a página atrás.
        for selector, cap in ((".chat-list", "580px"),
                              (".msgs", "460px"),
                              (".log-wrap", "540px")):
            rule = _rule(cx._STYLE, selector)
            self.assertIn(
                f"max-height:min({cap},calc(100dvh - 32px))", rule,
                selector)
            self.assertIn("overflow-y:auto", rule, selector)
            self.assertIn("overscroll-behavior:contain", rule, selector)
        popup = _rule(cx._STYLE, ".popup-inbox")
        self.assertIn("max-height:calc(100dvh - 24px)", popup)
        self.assertIn("overscroll-behavior:contain", popup)

    def test_todos_os_itens_do_menu_continuam_no_menu(self):
        # GitHub até Sair, na ordem aprovada, dentro do painel
        # rolável — nada tirado para caber.
        with mock.patch.object(up, "update_status", return_value={
                "phase": "idle", "message": ""}):
            menu = cx._user_menu_html("/caixinha?aba=fluxo")
        panel = menu.split("class='user-panel'", 1)[1]
        order = ["Usuário do painel", "GitHub", "Versão atual:",
                 "⬆ Atualizar versão", "Documentação",
                 "Trocar senha do painel", "Sair do painel"]
        positions = [panel.index(item) for item in order]
        self.assertEqual(positions, sorted(positions))
        # Botão Usuário (topo do menu) continua fora/acima do painel.
        self.assertLess(menu.index("Usuário</summary>"),
                        menu.index("class='user-panel'"))


if __name__ == "__main__":
    unittest.main()
