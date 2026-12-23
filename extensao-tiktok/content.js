// Só leitura: observa a conversa aberta, nunca clica, digita ou envia no TikTok.
const seen=new Set(JSON.parse(localStorage.getItem("atto_seen")||"[]"));
async function cfg(){return chrome.storage.local.get(["bridge","token","enabled"]);}
async function scan(){
 const {bridge,token,enabled}=await cfg();
 if(!enabled||!bridge||!token)return;
 const title=(document.querySelector('[data-e2e="chat-room-title"]')||{}).textContent||location.pathname;
 const nodes=document.querySelectorAll('[data-e2e="chat-message"], [class*="DivMessage"], [class*="message"]');
 for(const n of nodes){
   const text=(n.innerText||"").trim(); if(!text||text.length>4000)continue;
   const id=btoa(unescape(encodeURIComponent(title+"|"+text))).slice(0,180);
   if(seen.has(id))continue; seen.add(id);
   try{await fetch(bridge.replace(/\/$/,"")+"/extension/dm",{method:"POST",headers:{"Content-Type":"application/json","Authorization":"Bearer "+token},body:JSON.stringify({chat_id:title,message_id:id,name:title,text})});}catch(e){}
 }
 localStorage.setItem("atto_seen",JSON.stringify([...seen].slice(-500)));
}
new MutationObserver(()=>setTimeout(scan,800)).observe(document.body,{childList:true,subtree:true});
setInterval(scan,5000); scan();
