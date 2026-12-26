import os, sys, tempfile, threading, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.config import Config
from app.service import BridgeService
from app.store import Store

def _service():
    config = Config({"TIKSOCKET_TOKEN":"t","CHATWOOT_URL":"http://127.0.0.1:9","CHATWOOT_INBOX_IDENTIFIER":"TESTE","CHATWOOT_WEBHOOK_SECRET":"s","BRIDGE_DATA_DIR":tempfile.mkdtemp()})
    return BridgeService(config, Store(config.sqlite_path), mock.MagicMock(), mock.MagicMock())

class TestVigia(unittest.TestCase):
    def test_resync_sem_aba_e_para_no_logged_out(self):
        s=_service(); calls=[]
        s.resync=lambda: calls.append(1)
        t=threading.Thread(target=s.watchdog_loop,args=(0.01,),daemon=True); t.start()
        import time; time.sleep(0.05)
        self.assertGreaterEqual(len(calls),2)
        s.guard.on_logged_out(); before=len(calls); time.sleep(0.05)
        self.assertEqual(len(calls),before)
        s._stop.set(); t.join(1)
if __name__=="__main__": unittest.main()
