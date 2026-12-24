import pathlib, unittest
from app.status_guard import StatusGuard
from app.service import BridgeService

ROOT = pathlib.Path(__file__).resolve().parents[2]

class InstrumentacaoTest(unittest.TestCase):
    def test_espera_sessao_registra_inicio_e_resultado_sem_segredo(self):
        g = StatusGuard()
        g.log_session_wait_start(timeout_s=120, process="ponte")
        g.log_session_wait_result("logged_out", waited_s=6, process="ponte")
        ev = [e["event"] for e in g.events]
        self.assertEqual(ev, ["espera_sessao_inicio", "espera_sessao_resultado"])
        self.assertNotIn("cookie", str(g.events).lower().replace("sem_cookie", ""))

    def test_watch_logged_out_e_leitura(self):
        svc = BridgeService.__new__(BridgeService)
        svc.guard = StatusGuard(); svc.notes = []
        svc.note = svc.notes.append
        svc._session_watch_timeout_s = 5; svc._session_watch_interval_s = 0.01
        svc.guard.on_logged_out(process="teste")
        self.assertEqual(svc._watch_session(), "logged_out")
        svc.guard = StatusGuard(); svc.guard.mark_authenticated_read()
        self.assertEqual(svc._watch_session(), "leitura_autenticada")

    def test_patch_e_dockerfile_instrumentacao(self):
        patch = (ROOT / "tiksocket/patches/0002-instrumentacao-recarga-sessao.patch").read_text()
        docker = (ROOT / "tiksocket/Dockerfile").read_text()
        for trecho in ("has_session=no", "has_session=yes", "state_size",
                       "force=True", "boot: tiksocket"):
            self.assertIn(trecho, patch)
        self.assertIn("basicConfig", docker)
        self.assertIn("force=True", docker)
        self.assertIn("boot: tiksocket", docker)

if __name__ == "__main__":
    unittest.main()
