// Etapa 1: lista de conversas, sem abrir conversa e sem marcar como lida.
function visible(el){const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>40&&r.height>20&&s.visibility!=="hidden"&&s.display!=="none";}
async function scan(){
 const all=[...document.querySelectorAll('body *')].filter(visible);
 // Linhas/cartões prováveis da lista: texto com hora/data ou selo numérico.
 let rows=all.map(n=>(n.innerText||"").trim()).filter(t=>t.length>=3&&t.length<=500);
 rows=[...new Set(rows)].filter(t=>/(\d{1,2}:\d{2}|ontem|yesterday|\d{1,2}\/\d{1,2})/i.test(t));
 rows=rows.sort((a,b)=>a.length-b.length).filter((t,i,a)=>!a.some((o,j)=>j!==i&&o.length<t.length&&t.includes(o))).slice(0,50);
 const items=rows.map(t=>({preview:t,unread:/(^|\n)\s*[1-9]\d?\s*($|\n)|não lida|unread|nova mensagem/i.test(t)}));
 const prev=(await chrome.storage.local.get(["last_dm","seen_list"])).last_dm;
 const seen=new Set((await chrome.storage.local.get(["seen_list"])).seen_list||[]);
 const fresh=items.filter(i=>!seen.has(i.preview));
 for(const i of items)seen.add(i.preview);
 const cfg=await chrome.storage.local.get(["bridge","token","enabled","baseline_done"]);
 let sent=0,sendError="";
 if(cfg.enabled&&cfg.bridge&&cfg.token&&cfg.baseline_done){
   for(const i of fresh){
     const id=btoa(unescape(encodeURIComponent(i.preview))).slice(0,180);
     try{const r=await fetch(cfg.bridge.replace(/\/$/,"")+"/extension/dm",{method:"POST",headers:{"Content-Type":"application/json","Authorization":"Bearer "+cfg.token},body:JSON.stringify({chat_id:i.preview.split(/\n/)[0].slice(0,120),message_id:id,name:i.preview.split(/\n/)[0].slice(0,120),text:i.preview})});if(r.ok)sent++;else sendError="ponte respondeu "+r.status;}catch(e){sendError="não falou com a ponte: "+e.message; if(!document.getElementById("atto-alert")){const d=document.createElement("div");d.id="atto-alert";d.textContent="⚠️ DM nova não foi para o ATTO. Confira a extensão.";d.style.cssText="position:fixed;z-index:999999;right:16px;bottom:16px;background:#b00020;color:#fff;padding:14px;border-radius:12px;font:600 15px system-ui";document.body.append(d);setTimeout(()=>d.remove(),15000);};}
   }
 }
 if(!cfg.baseline_done)await chrome.storage.local.set({baseline_done:true});
 await chrome.storage.local.set({sent_last:sent,send_error:sendError,seen_list:[...seen].slice(-300),last_dm:{title:document.title,texts:items.map(i=>(i.unread?"● NÃO LIDA — ":"")+i.preview),fresh:fresh.length,at:new Date().toISOString(),url:location.href,found:all.length,diag:{frames:window===window.top?"principal":"iframe",data_e2e:[...new Set(all.map(n=>n.getAttribute&&n.getAttribute('data-e2e')).filter(Boolean))].slice(0,30)},state:items.length?"leu lista de conversas":"lista aberta, nenhuma conversa reconhecida"}});
}
new MutationObserver(()=>setTimeout(scan,800)).observe(document.documentElement,{childList:true,subtree:true});
setInterval(scan,3000); scan();
