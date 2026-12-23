chrome.runtime.onMessage.addListener((msg,sender,sendResponse)=>{
 if(msg.type!=="send_dm")return;
 (async()=>{try{const cfg=await chrome.storage.local.get(["bridge","token"]);
 const r=await fetch(cfg.bridge.replace(/\/$/,"")+"/extension/dm",{method:"POST",headers:{"Content-Type":"application/json","Authorization":"Bearer "+cfg.token},body:JSON.stringify(msg.payload)});
 sendResponse({ok:r.ok,status:r.status,text:await r.text()});}catch(e){sendResponse({ok:false,error:e.message});}})();
 return true;});
// Mantém aba TikTok viva em segundo plano/fixada/minimizado.
async function protect(){const tabs=await chrome.tabs.query({url:["https://www.tiktok.com/business-suite/messages*","https://www.tiktok.com/messages*"]});for(const t of tabs){try{await chrome.tabs.update(t.id,{autoDiscardable:false});}catch(e){}}}
chrome.runtime.onInstalled.addListener(protect);chrome.tabs.onUpdated.addListener(protect);chrome.alarms.create("protect",{periodInMinutes:1});chrome.alarms.onAlarm.addListener(protect);protect();