import hashlib,hmac,os,sys,time,unittest
sys.path.insert(0,os.path.join(os.path.dirname(__file__),'..'))
from app.config import Config
from app.server import verify_signature_reason
from app.service import BridgeService
class T(unittest.TestCase):
 def test_reason(self):
  ts=str(int(time.time()));body=b'{"event":"message_created"}'
  sig='sha256='+hmac.new(b'channel-secret',f'{ts}.'.encode()+body,hashlib.sha256).hexdigest()
  self.assertEqual(verify_signature_reason('channel-secret',ts,sig,body),'ok')
  self.assertEqual(verify_signature_reason('hmac-token',ts,sig,body),'assinatura_nao_confere')
  self.assertEqual(verify_signature_reason('x',None,None,body),'sem_headers_assinatura')
  self.assertEqual(verify_signature_reason('x',str(int(time.time())-1000),sig,body),'timestamp_fora_da_tolerancia')
 def test_config_trim(self):
  c=Config({'TIKSOCKET_TOKEN':'t','CHATWOOT_URL':'https://x','CHATWOOT_WEBHOOK_SECRET':' "abc" ','CHATWOOT_INBOX_IDENTIFIER':' id '})
  self.assertEqual(c.chatwoot_webhook_secret,'abc');self.assertEqual(c.chatwoot_inbox_identifier,'id')
 def test_history(self):
  self.assertTrue(BridgeService._is_imported_history({'created_at':int(time.time())-3600}))
  self.assertTrue(BridgeService._is_imported_history({'additional_attributes':{'tiktok_history':True}}))
  self.assertTrue(BridgeService._is_imported_history({'source_id':'tiktok-history-1'}))
  self.assertFalse(BridgeService._is_imported_history({'created_at':int(time.time())}))
if __name__=='__main__':unittest.main()
