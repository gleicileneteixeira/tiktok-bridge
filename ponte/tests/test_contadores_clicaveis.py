import unittest
from ponte.app.service import BridgeService
from ponte.app.server import render_status_page
class FakeStore:
 def get_state(self,k): return None
class C: pass
class S(BridgeService):
 def __init__(self):
  self.counters={"dm_recebida":2,"comentario_recebido":0,"enviada":1,"erro":0}
  self.recent_lines=[];self.connection="open";self.last_dm_at=self.last_comment_at=self.last_send_at=None
  self._message_ledger=[];self._ledger_seq=0
  import threading;self._ledger_lock=threading.Lock();self.guard=type("G",(),{"status_text":lambda self:"","is_connected":lambda self:False,"allow_query":lambda self:True})()
 def _now(self): return "agora"
 def effective_inbox_identifier(self): return ""
class T(unittest.TestCase):
 def test_filtros(self):
  s=S();s.record_message("recebida","1","oi","Ana");s.record_message("recebida","2","ajuda","Bia");s.record_message("enviada","1","olá")
  self.assertEqual([x["name"] for x in s.message_list("recebidas","respondidas")],["Ana"])
  self.assertEqual([x["name"] for x in s.message_list("recebidas","nao_respondidas")],["Bia"])
  html=render_status_page(s,{}, "",lista="recebidas",filtro="nao_respondidas")
  self.assertIn("DMs recebidas: 2",html);self.assertIn("Não respondidas",html);self.assertIn("Bia",html)
if __name__=="__main__":unittest.main()
