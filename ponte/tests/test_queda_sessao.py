"""Queda de sessao 2026-12-24: listener espurio, QR concorrente, 429."""
import os, sys, tempfile, time, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.config import Config
from app.service import BridgeService
from app.store import Store
from app.tiksocket_client import TikSocketError

def _service():
    config = Config({"BRIDGE_LIGHT_MODE":"false","ACCEPT_MESSAGE_REQUESTS":"true","SEEN_WATCH_ENABLED":"true","TIKSOCKET_TOKEN":"t","CHATWOOT_URL":"http://127.0.0.1:9",
        "CHATWOOT_INBOX_IDENTIFIER":"TESTE","CHATWOOT_WEBHOOK_SECRET":"s",
        "BRIDGE_DATA_DIR":tempfile.mkdtemp(),"COMMENT_POLL_SECONDS":"300","COMMENTS_ENABLED":"true"})
    tiktok, chatwoot = mock.MagicMock(), mock.MagicMock()
    return BridgeService(config, Store(config.sqlite_path), tiktok, chatwoot), tiktok

class TestQueda(unittest.TestCase):
    def test_listener_espurio_nao_derruba_sessao_viva(self):
        s,t=_service(); t.me.return_value={"username":"gleicy.cnh"}
        s.handle_event("connection.update",{"connection":"close"})
        self.assertTrue(s.guard.allow_query()); self.assertTrue(s.guard.is_connected())
        self.assertIn("logged_out_suspeito_ignorado",[e["event"] for e in s.guard.events])
    def test_logged_out_confirmado_para_tudo(self):
        s,t=_service(); t.me.side_effect=TikSocketError(409,"logged_out","logged_out")
        s.handle_event("connection.update",{"connection":"close"})
        self.assertFalse(s.guard.allow_query())
        self.assertIn("logged_out_confirmado",[e["event"] for e in s.guard.events])
    def test_qr_concorrente_ignorado(self):
        s,t=_service(); t.request_qr.return_value={"state":"qr"}
        s.request_new_qr(); s.request_new_qr()
        t.request_qr.assert_called_once()
        self.assertIn("qr_concorrente_ignorado",[e["event"] for e in s.guard.events])
    def test_429_backoff_sem_derrubar(self):
        s,t=_service(); s._my_username="gleicy.cnh"
        t.notifications.side_effect=TikSocketError(429,"rate_limited","wait")
        s.poll_comments(); s.poll_comments()
        t.notifications.assert_called_once(); self.assertTrue(s.guard.allow_query())
        self.assertIn("rate_limit_backoff",[e["event"] for e in s.guard.events])
    def test_pausa_varredura_pos_login(self):
        s,t=_service(); s._login_flow_started_at=time.monotonic()
        s.handle_event("connection.update",{"connection":"open"})
        s.poll_comments(); t.notifications.assert_not_called()
    def test_listener_close_logged_out_para_sem_chamar_me(self):
        s,t=_service(); t.me.return_value={"username":"gleicy.cnh"}
        s.handle_event("connection.update",{"connection":"close","reason":"logged_out"})
        t.me.assert_not_called()
        self.assertFalse(s.guard.allow_query())
        self.assertEqual(s.connection,"fechado")
        self.assertIn("logged_out_confirmado",[e["event"] for e in s.guard.events])
        self.assertNotIn("logged_out_suspeito_ignorado",[e["event"] for e in s.guard.events])
    def test_open_depois_do_qr_prova_com_resync(self):
        s,t=_service(); t.chats.return_value=[]
        s.handle_event("connection.update",{"connection":"close","reason":"logged_out"})
        t.request_qr.return_value={"state":"qr"}
        s.request_new_qr()
        self.assertTrue(s.guard.allow_query())
        self.assertEqual(s.status_text(),"Desconhecido")
        s.handle_event("connection.update",{"connection":"open"})
        t.chats.assert_called_once()
        self.assertEqual(s.status_text(),"Conectado")
        self.assertTrue(s.guard.is_connected())
    def test_prova_com_trava_parada_nao_loga_sessao_viva(self):
        s,t=_service(); t.me.return_value={"username":"gleicy.cnh"}
        s.guard.on_logged_out(process="teste")
        self.assertFalse(s._confirm_logged_out("teste"))
        self.assertFalse(s.guard.is_connected())
        self.assertNotIn("logged_out_suspeito_ignorado",[e["event"] for e in s.guard.events])
    def test_no_session_running_para_consultas(self):
        # ReLttk sem sessão devolvia 502 'no session is running' e a
        # ponte consultava de novo a cada poucos segundos para sempre.
        s,t=_service()
        t.chats.side_effect=TikSocketError(502,"relttk","no session is running")
        s.resync(force=True)
        self.assertFalse(s.guard.allow_query())
        s.resync(force=True)
        t.chats.assert_called_once()
    def test_resync_falha_tem_backoff_finito(self):
        s,t=_service()
        t.chats.side_effect=TikSocketError(502,"relttk","erro qualquer")
        s.resync(); s._last_resync_at=0.0; s.resync()
        t.chats.assert_called_once()
        self.assertGreater(s._resync_next_at, time.monotonic())
if __name__=="__main__": unittest.main()
