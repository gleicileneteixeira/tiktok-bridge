import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.status_guard import StatusGuard, ip_hash, ua_summary

class FakeClock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t

class TestStatusGuard(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(); self.alerts = []
        self.g = StatusGuard(alert=self.alerts.append, clock=self.clock)

    def test_open_sem_leitura_nao_e_conectado(self):
        self.assertEqual(self.g.status_text(), "Desconhecido")
        self.assertFalse(self.g.is_connected())

    def test_conectado_so_apos_leitura_autenticada_recente(self):
        self.g.mark_authenticated_read()
        self.assertEqual(self.g.status_text(), "Conectado")
        self.clock.t += 601
        self.assertEqual(self.g.status_text(), "Desconhecido")

    def test_logged_out_para_consultas_e_avisa_uma_vez(self):
        self.g.mark_authenticated_read()
        queries = 0
        for i in range(10):
            if i == 3:
                self.g.on_logged_out(); self.g.on_logged_out()
            if self.g.allow_query():
                queries += 1
        self.assertEqual(queries, 3)  # zero consultas após a parada
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.g.status_text(), "Desconectado")

    def test_retomada_so_manual_e_sem_conectado_automatico(self):
        self.g.on_logged_out()
        self.assertFalse(self.g.mark_authenticated_read())
        self.assertEqual(self.g.status_text(), "Desconectado")
        self.g.manual_resume()
        self.assertTrue(self.g.allow_query())
        self.assertEqual(self.g.status_text(), "Desconhecido")
        self.g.mark_authenticated_read()
        self.assertEqual(self.g.status_text(), "Conectado")

    def test_registros_sem_segredo(self):
        self.g.log_login_accepted(process="ponte", ip="203.0.113.9",
                                  user_agent="Mozilla Chrome/120.0 Safari")
        self.g.log_session_saved(True, 1234, volume_mounted=True, process="tiksocket")
        self.g.log_volume(True, process="tiksocket")
        self.g.mark_authenticated_read(process="ponte")
        self.g.on_logged_out(process="ponte")
        blob = str(self.g.events)
        self.assertNotIn("203.0.113.9", blob)
        self.assertIn(ip_hash("203.0.113.9"), blob)
        self.assertEqual(ua_summary("x Chrome/120.0 y"), "Chrome/120.0")
        self.assertEqual([e["event"] for e in self.g.events],
            ["login_aceito", "sessao_salva", "volume",
             "primeira_leitura_autenticada", "logged_out"])

if __name__ == "__main__":
    unittest.main()
