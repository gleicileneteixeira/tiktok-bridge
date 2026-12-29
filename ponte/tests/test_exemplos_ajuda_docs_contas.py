"""Exemplos editáveis, ajuda (?), GitHub/documentação e multi-contas.

Sem rede, sem push. Regras provadas:
- exemplo pré-preenchido é só exibição: efetivo vazio, nada dispara
  sozinho; salvar na tela torna efetivo, apagar não ressuscita;
- cada campo difícil tem (?) clicável com exemplo de uso;
- GitHub, atualização e documentação ficam dentro do bonequinho;
- conta nova nasce preparada/desligada e separada, conta atual intacta.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.caixinha import (  # noqa: E402
    GITHUB_REPO_URL, render_caixinha_page, render_documentation_page)
from app.config import (  # noqa: E402
    DEFAULT_AUTO_UNKNOWN_TEXTS, DEFAULT_COMMENT_AUTO_KEYWORDS,
    DEFAULT_COMMENT_AUTO_TEXTS, Config)
from app.service import BridgeService  # noqa: E402
from app.store import Store  # noqa: E402


def _service(**overrides):
    values = {
        "TIKSOCKET_TOKEN": "token-teste",
        "CHATWOOT_URL": "http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER": "TESTE",
        "CHATWOOT_WEBHOOK_SECRET": "segredo-teste",
        "BRIDGE_STATUS_TOKEN": "segredo",
        "BRIDGE_HOST": "127.0.0.1",
        "BRIDGE_PORT": "0",
        "BRIDGE_DATA_DIR": tempfile.mkdtemp(),
        "AUTO_MESSAGE_DELAY_SECONDS": "0.05",
        "AUTO_MESSAGE_MIN_INTERVAL_SECONDS": "0",
    }
    values.update(overrides)
    config = Config(values)
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    tiktok.login_state.return_value = {
        "state": "open", "profile": {"username": "gleicy.cnh"}}
    tiktok.chats.return_value = []
    tiktok.messages.return_value = []
    tiktok.send_message.return_value = {"ok": True}
    chatwoot.ensure_conversation.return_value = 7
    chatwoot.create_message.return_value = {"id": 99}
    service = BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot)
    service.guard.mark_authenticated_read(process="teste")
    return service, tiktok, chatwoot


def _config_page(service):
    ui = mock.MagicMock()
    ui.chats.return_value = []
    return render_caixinha_page({"aba": ["configuracoes"]}, service, ui)


def _fluxo_page(service):
    ui = mock.MagicMock()
    ui.chats.return_value = []
    return render_caixinha_page({"aba": ["fluxo"]}, service, ui)


class TestExemplosEditaveis(unittest.TestCase):
    def test_exemplos_so_exibicao_efetivo_vazio_e_desligado(self):
        service, tiktok, _ = _service()
        settings = service.caixinha_settings()
        # Exibição pré-preenchida para ela ver/editar...
        self.assertIn("WhatsApp", settings["auto_message_display_text"])
        self.assertEqual(
            settings["comment_auto_keywords_display_text"],
            "\n".join(DEFAULT_COMMENT_AUTO_KEYWORDS))
        self.assertEqual(
            settings["comment_auto_display_text"],
            "\n".join(DEFAULT_COMMENT_AUTO_TEXTS))
        self.assertEqual(
            settings["auto_unknown_display_text"],
            "\n".join(DEFAULT_AUTO_UNKNOWN_TEXTS))
        # ...mas efetivo de comentários/desconhecida continua vazio e
        # tudo desligado: exemplo sozinho não dispara nada.
        self.assertEqual(settings["comment_auto_texts"], [])
        self.assertEqual(settings["comment_auto_keywords"], [])
        self.assertEqual(settings["auto_unknown_texts"], [])
        self.assertFalse(settings["auto_message_enabled"])
        self.assertFalse(settings["comment_auto_enabled"])
        # Leitura sempre viva; exemplo sozinho não responde nada.
        self.assertTrue(settings["comments_enabled"])
        self.assertFalse(service._schedule_auto_message(
            "c1", episode="m1", text="oi"))
        tiktok.send_message.assert_not_called()
        service.stop()

    def test_pagina_mostra_exemplos_e_aviso(self):
        service, _, _ = _service()
        page = _fluxo_page(service)
        for text in DEFAULT_COMMENT_AUTO_TEXTS + DEFAULT_AUTO_UNKNOWN_TEXTS:
            self.assertIn(text.split("{usuario}")[0].strip()[:20], page)
        self.assertIn("Exemplo já preenchido para você editar", page)
        self.assertIn("nada envia enquanto a automática estiver desligada",
                      page)
        service.stop()

    def test_salvar_exemplo_torna_efetivo_mas_desligado_nao_dispara(self):
        service, tiktok, _ = _service()
        settings = service.caixinha_settings()
        service.update_caixinha_settings(
            True, False, settings["auto_message_display_text"],
            comment_auto_enabled=False,
            comment_auto_keywords=settings[
                "comment_auto_keywords_display_text"],
            comment_auto_text=settings["comment_auto_display_text"],
            auto_unknown_text=settings["auto_unknown_display_text"])
        saved = service.caixinha_settings()
        self.assertEqual(saved["comment_auto_texts"],
                         list(DEFAULT_COMMENT_AUTO_TEXTS))
        self.assertEqual(saved["auto_unknown_texts"],
                         list(DEFAULT_AUTO_UNKNOWN_TEXTS))
        self.assertFalse(saved["auto_message_enabled"])
        self.assertFalse(saved["comment_auto_enabled"])
        self.assertFalse(service._schedule_auto_message(
            "c1", episode="m1", text="oi"))
        tiktok.send_message.assert_not_called()
        service.stop()

    def test_apagar_exemplo_nao_ressuscita(self):
        service, _, _ = _service()
        service.update_caixinha_settings(
            True, False, "Oi, chama no WhatsApp",
            comment_auto_enabled=False, comment_auto_keywords="",
            comment_auto_text="", auto_unknown_text="")
        settings = service.caixinha_settings()
        self.assertEqual(settings["comment_auto_keywords_display_text"], "")
        self.assertEqual(settings["comment_auto_display_text"], "")
        self.assertEqual(settings["auto_unknown_display_text"], "")
        service.stop()

    def test_exemplos_cabem_em_150(self):
        for text in DEFAULT_COMMENT_AUTO_TEXTS + DEFAULT_AUTO_UNKNOWN_TEXTS:
            self.assertLessEqual(len(text), 150, text)


class TestAjudaClicavel(unittest.TestCase):
    def test_campos_dificeis_tem_interrogacao_com_exemplo(self):
        service, _, _ = _service()
        page = _fluxo_page(service) + _config_page(service)
        self.assertGreaterEqual(page.count("<details class='help'>"), 12)
        self.assertGreaterEqual(page.count("aria-label='Ajuda:"), 12)
        for trecho in (
                "Ajuda: Regex do DM", "(?i)(oi|olá|menu)",
                "Ajuda: Regex dos comentários", "(?i)(kit|preço|valor|quero)",
                "Ajuda: Gatilho do DM", "quero um orçamento",
                "Ajuda: Mensagem quando não entender",
                "Ajuda: Palavra de saída", "#sair",
                "Ajuda: Ignorar IDs ou @", "@concorrente",
                "Ajuda: Multi-contas"):
            self.assertIn(trecho, page)
        service.stop()


class TestGithubEDocumentacao(unittest.TestCase):
    def test_git_atualizacao_e_documentacao_dentro_do_bonequinho(self):
        service, _, _ = _service()
        page = _config_page(service)
        before_menu, menu = page.split("class='user-menu'", 1)
        # Nada dos três espalhado no topo, fora do bonequinho.
        self.assertNotIn(GITHUB_REPO_URL, before_menu)
        self.assertNotIn("href='/caixinha/documentacao'", before_menu)
        self.assertNotIn("⬆ Atualizar versão", before_menu)
        # Dentro do menu, nesta ordem: Git, atualização, documentação.
        self.assertIn(GITHUB_REPO_URL, menu)
        self.assertIn("aria-label='GitHub: repositório do robô'", menu)
        self.assertIn("target='_blank'", menu)
        self.assertIn("href='/caixinha/documentacao'", menu)
        self.assertLess(menu.index(GITHUB_REPO_URL),
                        menu.index("⬆ Atualizar versão"))
        self.assertLess(menu.index("⬆ Atualizar versão"),
                        menu.index("href='/caixinha/documentacao'"))
        self.assertEqual(page.count("⬆ Atualizar versão"), 1)
        service.stop()

    def test_pagina_documentacao_propria(self):
        service, _, _ = _service()
        page = render_documentation_page(service)
        for trecho in (
                "Documentação do robô", "O que o robô faz",
                "Funciona com a aba fechada", "Mensagem automática",
                "Comentários automáticos", "Multi-contas",
                "Se algo der errado", GITHUB_REPO_URL,
                "href='/caixinha/documentacao'"):
            self.assertIn(trecho, page)
        service.stop()


class TestMultiContasPreparadas(unittest.TestCase):
    def test_conta_nova_separada_desligada_atual_intacta(self):
        service, tiktok, _ = _service()
        before = service.caixinha_settings()
        self.assertEqual(len(before["accounts"]), 1)
        self.assertTrue(before["accounts"][0]["is_default"])
        tiktok.reset_mock()
        account = service.create_prepared_account("Loja 2", "@loja.dois")
        self.assertEqual(account["status"], "prepared")
        self.assertEqual(account["session_name"], "loja-dois")
        # Preparar não loga, não lê QR, não chama o TikTok.
        tiktok.assert_not_called()
        after = service.caixinha_settings()
        self.assertEqual(len(after["accounts"]), 2)
        current, new = after["accounts"]
        self.assertTrue(current["is_default"])
        self.assertFalse(new["is_default"])
        self.assertEqual(new["status"], "prepared")
        # Conexão da nova: própria, inativa e sem caixa copiada.
        self.assertEqual(len(new["connections"]), 1)
        self.assertFalse(new["connections"][0]["active"])
        self.assertFalse(new["connections"][0]["has_inbox"])
        # Conta atual segue mandando: configurações iguais.
        self.assertEqual(after["auto_message_enabled"],
                         before["auto_message_enabled"])
        self.assertEqual(after["auto_message_text"],
                         before["auto_message_text"])
        page = _config_page(service)
        self.assertIn("Contas do TikTok (multi-contas)", page)
        self.assertIn("Loja 2 (@loja.dois)", page)
        self.assertIn("preparada e desligada, sem login", page)
        self.assertIn("conta atual, atendendo agora", page)
        service.stop()

    def test_sessao_unica_e_nome_obrigatorio(self):
        service, _, _ = _service()
        first = service.create_prepared_account("Loja", "loja")
        second = service.create_prepared_account("Outra Loja", "loja")
        self.assertNotEqual(first["session_name"], second["session_name"])
        with self.assertRaises(ValueError):
            service.create_prepared_account("", "")
        service.stop()


if __name__ == "__main__":
    unittest.main()
