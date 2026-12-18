function compactNote(item){
  return mobileTables.matches && item.note ? '<div class="muted" style="margin-bottom:8px;white-space:normal">'+esc(item.note)+'</div>' : '';
}
function rarityDiamond(item){
  const level=rarityLevel(item);
  if(!level)return "";
  const label=RARITY_LABELS[level];
  return '<span class="rarity-diamond" role="img" data-rarity="'+level+'" aria-label="'+label+'" title="'+label+'"></span>';
}

function priceContent(item,icon){
  const text=icon+esc(item.price);
  return item.low_funds && item.shortfall
    ? '<button type="button" class="funds-button" data-shortfall="'+esc(item.shortfall)+'">'+text+'</button>'
    : text;
}

const fundsTip=document.createElement("div");
fundsTip.id="funds-tip";
fundsTip.setAttribute("role","tooltip");
fundsTip.hidden=true;
document.body.append(fundsTip);
let fundsOwner=null;
function hideShortfall(){
  fundsOwner?.removeAttribute("aria-describedby");
  fundsOwner=null;
  fundsTip.hidden=true;
}
function showShortfall(button){
  if(fundsOwner!==button)hideShortfall();
  fundsOwner=button;
  fundsTip.textContent=translate("Eksik")+" · "+button.dataset.shortfall;
  fundsTip.style.left="8px";
  fundsTip.hidden=false;
  button.setAttribute("aria-describedby","funds-tip");
  const r=button.getBoundingClientRect();
  const x=r.left+(r.width-fundsTip.offsetWidth)/2;
  const y=r.top-8-fundsTip.offsetHeight;
  fundsTip.style.left=Math.max(8,Math.min(x,innerWidth-fundsTip.offsetWidth-8))+"px";
  fundsTip.style.top=(y>=8?y:r.bottom+8)+"px";
}
for(const name of ["pointerover","focusin","click"]){
  document.addEventListener(name,e=>{
    const button=e.target.closest?.(".funds-button");
    if(!button){if(name!=="pointerover")hideShortfall();return;}
    if(name==="click")e.stopPropagation();
    if(name!=="pointerover"||e.pointerType!=="touch")showShortfall(button);
  },true);
}
document.addEventListener("pointerout",e=>{
  if(fundsOwner&&e.pointerType!=="touch"&&fundsOwner.contains(e.target)&&!fundsOwner.contains(e.relatedTarget))hideShortfall();
});
document.addEventListener("focusout",e=>{if(e.target===fundsOwner)hideShortfall();});
document.addEventListener("keydown",e=>{if(e.key==="Escape")hideShortfall();});
window.addEventListener("resize",hideShortfall);
window.addEventListener("scroll",hideShortfall,true);
window.addEventListener("blur",hideShortfall);

function inspectActions(i){
  const caps=i.compare || {};
  const valid=n=>Number.isFinite(n)&&n>0&&n<=100;
  if(i.kind!=="Silah" || Object.keys(caps).length!==5 || i.stats?.length!==5 ||
     new Set(i.stats.map(s=>s.name)).size!==5 || !i.stats.every(s=>valid(caps[s.name])&&valid(s.max)))return "";
  const rows=i.stats.map(s=>{
    const before=caps[s.name],after=s.max;
    const change=after>before?"stat-up":after<before?"stat-down":"";
    return '<div class="inventory-row"><span>'+esc(s.name)+'</span><span class="mono comparison-values">'+before+' → <span class="'+change+'">'+after+'</span></span></div>';
  }).join("");
  return '<details class="inventory-details"><summary>Karşılaştır</summary><div class="inventory-row"><span>Envanter</span>→<span>Mağazadaki</span></div>'+rows+'</details>';
}
function prepareTarget(i){
  document.getElementById("w-mark").value="";
  refreshWeaponOptions();
  if(i?.kind==="Curio"){
    document.getElementById("tab-add-c").click();
    if(i.arch)document.getElementById("c-arch").value=i.arch;
    const stat=i.stat||"";
    const preset=/Stamina/i.test(stat)?"stamina_any":/Health/i.test(stat)?(stat.includes("20%")?"health_20":"health_21"):(stat.includes("16%")?"toughness_16":"toughness_17");
    document.getElementById("c-preset").value=preset;
    return;
  }
  document.getElementById("tab-add-w").click();
  if(!i?.pattern || i.tier==="target")return;
  const form=document.getElementById("w-arch");
  const index=WEAPON_CATALOG.findIndex(w=>w.pattern===i.pattern&&w.classes.includes(i.arch));
  if(index<0)return;
  form.value=i.arch;
  refreshWeaponOptions();
  document.getElementById("w-name").value=index;
  document.getElementById("w-mark").value=i.mark?"Mk "+i.mark.toUpperCase():"";
  const select=document.getElementById("w-dump");
  if(!Array.from(select.options).some(o=>o.value===i.dump))select.add(new Option(i.dump,i.dump));
  select.value=i.dump;
}

// Keep the view local to this browser. Ignore obsolete classes and filter values.
function saveView(){
  try{localStorage.setItem("arsenal.view", JSON.stringify({
    cls:activeClassFilter, store:storeFilter, type:typeFilter, mode:rollMode,
    search:searchQuery, closed:[...closedClasses]
  }));}catch{}
}
function restoreView(){
  let v;
  try{v=JSON.parse(localStorage.getItem("arsenal.view"));}catch{}
  if(!v || typeof v!=="object")return;
  if(CLASSES.some(c=>(c.id||c.archetype)===v.cls))activeClassFilter=v.cls;
  function restore(key,value){
    const buttons=[...document.querySelectorAll("[data-"+key+"]")];
    const chosen=buttons.find(b=>b.dataset[key]===value);
    if(!chosen)return "all";
    buttons.forEach(b=>{b.classList.toggle("active",b===chosen);b.setAttribute("aria-pressed",String(b===chosen));});
    return value;
  }
  storeFilter=restore("sf",v.store);
  typeFilter=restore("tf",v.type);
  const select=document.getElementById("roll-mode");
  if([...select.options].some(o=>o.value===v.mode))rollMode=select.value=v.mode;
  if(typeof v.search==="string")document.getElementById("search-box").value=searchQuery=v.search;
  if(Array.isArray(v.closed))for(const c of CLASSES){
    const id=c.character_id||((c.id||c.archetype||"")+"|"+(c.char_name||""));
    if(v.closed.includes(id))closedClasses.add(id);
  }
}
function upgradeMark(i){
  if(!i.upgrade)return "";
  const label="Aynı Mk’da daha yüksek potansiyel";
  return '<span class="upgrade-mark" role="img" title="'+label+'" aria-label="'+label+'">↑</span> ';
}

const onlyTargets=document.getElementById("only-targets");
const alertPrefs=window.ARSENAL_ALERTS||{};
onlyTargets.checked=!!alertPrefs.only_targets;
onlyTargets.disabled=!LIVE_MODE;
let savingAlerts=Promise.resolve(),pendingAlerts=0;
function applyAlerts(prefs){
  Object.assign(alertPrefs,prefs);
  onlyTargets.checked=!!alertPrefs.only_targets;
  if(alertPrefs.visual===false){
    pendingTabNotice="";updateTabTitle();
    document.getElementById("auto-scan-notice")?.classList.add("hidden");
  }
  window.dispatchEvent(new Event("arsenal:notifications"));
}
window.addEventListener("storage",e=>{
  if(e.key==="arsenal.alerts" && e.newValue && !pendingAlerts){
    try{applyAlerts(JSON.parse(e.newValue));}catch{}
  }
});
function saveAlerts(change){
  if(!LIVE_MODE){applyAlerts(change);return;}
  pendingAlerts++;
  savingAlerts=savingAlerts.then(async()=>{
    const res=await fetch("/api/alerts",{method:"POST",headers:{"Content-Type":"application/json","X-Panel-Token":window.PANEL_TOKEN},body:JSON.stringify(change),keepalive:true});
    if(!res.ok)throw Error();
    Object.assign(alertPrefs,await res.json());
    try{localStorage.setItem("arsenal.alerts",JSON.stringify(alertPrefs));}catch{}
  }).catch(()=>{
    showToast("Bildirim ayarları kaydedilemedi","err");
  }).finally(()=>{if(--pendingAlerts===0)applyAlerts(alertPrefs);});
}
onlyTargets.addEventListener("change",()=>{
  if(onlyTargets.checked){pendingTabNotice="";updateTabTitle();}
  saveAlerts({only_targets:onlyTargets.checked});
});

// The local process generates a new session on restart. Read only the same-origin
// bootstrap, never replay a write. The status check still guards profile/version.
async function renewPanelSession(){
  const page=await fetch("/",{cache:"no-store",mode:"same-origin",redirect:"error"});
  if(!page.ok)return false;
  const token=(await page.text()).match(/<script>window[.]PANEL_TOKEN = "([a-f0-9]{64})";/i)?.[1];
  if(!token || token===window.PANEL_TOKEN)return false;
  window.PANEL_TOKEN=token;
  return true;
}

async function followPanel(){
  let version=initialHtmlMtime;
  if(window.PANEL_DAEMON===false && window.EventSource){
    let stream, retry, paused=false;
    const connect=()=>{
      if(paused)return;
      stream=new EventSource("/api/tab?t="+encodeURIComponent(window.PANEL_TOKEN));
      stream.onmessage=e=>{if(e.data!==version){version=e.data;void refreshLiveStatus();}};
      stream.onerror=()=>{
        stream.close();
        retry=setTimeout(async()=>{
          if(paused)return;
          await refreshLiveStatus();
          connect();
        },2000);
      };
    };
    window.addEventListener("pagehide",()=>{paused=true;clearTimeout(retry);stream?.close();});
    window.addEventListener("pageshow",e=>{if(e.persisted){paused=false;connect()}});
    connect();return;
  }
  while(LIVE_MODE){
    try{
      const r=await fetch("/api/changes?version="+encodeURIComponent(version),{cache:"no-store",headers:{"X-Panel-Token":window.PANEL_TOKEN},signal:AbortSignal.timeout(40000)});
      if(r.status===403){
        const previous=window.PANEL_TOKEN;
        await refreshLiveStatus();
        if(previous!==window.PANEL_TOKEN)continue;
      }
      if(!r.ok)throw Error();
      const data=await r.json();
      if(data.version!==version){
        version=data.version;
        await refreshLiveStatus();
      }
    }catch{await new Promise(done=>setTimeout(done,10000));}
  }
}

function newTag(item){
  return item.is_new ? ' <span class="new-tag">YENİ</span>' : '';
}

let lastMod=null;
const syncCard=document.getElementById("sync-card");
function syncDetails(mod){
  if(mod)lastMod=mod;
  const total=coverage.total||0, now=Date.now()/1000;
  const count=k=>(coverage[k]||[]).filter(end=>end>now).length;
  const rows=[["Armoury",count("armoury")],["Melk",count("melk")],["Envanter",coverage.inventory||0]];
  document.getElementById("sync-summary").innerHTML=rows.map(([label,n])=>'<div><span>'+label+'</span><b class="'+(n<total?'incomplete':'')+'">'+n+'/'+total+'</b></div>').join("")+
    '<div><span>Bakiyeler</span>'+(coverage.wallet_time?'<b><time data-panel-time="'+esc(coverage.wallet_time)+'">'+esc(formatPanelTimestamp(coverage.wallet_time))+'</time></b>':'<span class="incomplete">Oyun verisi bekleniyor</span>')+'</div>'+
    (coverage.review?'<div><span>İncelenecek silahlar</span><b class="incomplete">'+Number(coverage.review)+'</b></div>':'');
  const guide=document.getElementById("setup-guide");
  const live=!!lastMod?.active;
  if(window.SETUP_CHECKED){
    const state=document.createElement("div");
    state.innerHTML='<span>Mod Loader / DMF</span><b class="'+(live?'':'incomplete')+'">'+(live?'Bağlı':'Sinyal yok')+'</b>';
    document.getElementById("sync-summary").append(state);
  }
  guide.hidden=!!total||!window.SETUP_CHECKED;
  if(!guide.hidden)guide.innerHTML='<b>'+(live?'✓ ':'')+'Mod Loader · DMF · AccountTracker</b><strong>'+(lastMod?.active?'İlk eşitleme bekleniyor':'Karakter seçimine geç')+'</strong><span>Kurulum dosyaları bulundu</span>';
}
function setDetails(open){
  const btn=document.getElementById("mod-status");
  if(!btn)return;
  syncCard.hidden=!open;
  btn.setAttribute("aria-expanded",String(open));
  if(!open)return;
  syncDetails();
  placeDetails(btn);
}
function placeDetails(btn){
  const r=btn.getBoundingClientRect();
  const below=innerHeight-r.bottom-12, above=r.top-12;
  const down=below>=Math.min(syncCard.scrollHeight+2,innerHeight*.68,480)||below>=above;
  syncCard.style.maxHeight=Math.min(480,innerHeight*.68,Math.max(90,down?below:above))+"px";
  syncCard.style.left=Math.max(6,Math.min(r.left,innerWidth-syncCard.offsetWidth-6))+"px";
  syncCard.style.top=Math.max(5,down?r.bottom+6:r.top-syncCard.offsetHeight-6)+"px";
}
document.addEventListener("click",e=>{
  if(e.target.closest("#mod-status"))setDetails(syncCard.hidden);
  else if(!syncCard.contains(e.target))setDetails(false);
});
document.addEventListener("keydown",e=>{
  if(e.key==="Escape"&&!syncCard.hidden){
    setDetails(false);
    document.getElementById("mod-status")?.focus({preventScroll:true});
  }
});
window.addEventListener("scroll",()=>{
  if(syncCard.hidden)return;
  const btn=document.getElementById("mod-status");
  const rect=btn?.getBoundingClientRect();
  if(!rect || rect.bottom<=0 || rect.top>=innerHeight)setDetails(false);
  else placeDetails(btn);
},{passive:true});
window.addEventListener("resize",()=>setDetails(false));
function dropExpired(){
 const valid=i=>!i.expires||i.expires*1000>Date.now();
 const deadlines=[...(coverage.armoury||[]),...(coverage.melk||[])];
 const expired=deadlines.filter(t=>t*1000<=Date.now()).length;
 if(!expired||coverage.expiredChecked===expired)return;
 coverage.expiredChecked=expired;
 for(const c of CLASSES)c.items=c.items.filter(valid);
 TARGETS_LIVE=TARGETS_LIVE.filter(valid);
 if(!TARGETS_LIVE.length)document.querySelector("#scan-offers .panel-target")?.remove();
 const n=document.querySelector("#scan-offers .count-tag");if(n)n.textContent=TARGETS_LIVE.length;
 const region=document.getElementById("scan-warning");
 region.querySelector(".rotation-wait")?.remove();
 region.insertAdjacentHTML("afterbegin",'<div class="rotation-wait" role="status"><svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><circle cx="8" cy="8" r="6.3"/><path d="M8 4.5V8l2.5 1.5"/></svg><span>Yeni mağaza verisi bekleniyor</span><small></small></div>');
 const shops=[["Armoury",coverage.armoury],["Melk",coverage.melk]];
 region.querySelector(".rotation-wait small").textContent=shops.filter(([,arr])=>arr?.length)
   .map(([name,arr])=>name+" "+(arr.some(t=>t*1000<=Date.now())?"…":"✓")).join("  ·  ");
 document.querySelector(".scan-state-dot")?.classList.remove("ok");
 expandedRowKey=expandedBuyKey=null;
 if(selectedInspectItem&&!valid(selectedInspectItem.item)){selectedInspectItem=null;selectDefaultInspectItem();}
 renderBuyTargets();renderClassTabs();render();syncDetails();updateCountdown();
}

// Portable target lists never contain inventory, character IDs or free-form notes.
function shareTargets(data){
 const text=(s,n)=>typeof s==="string"&&s.trim()&&s.length<=n&&!/[<>\x00-\x1f]/.test(s);
 const requireValid=ok=>{if(!ok)throw Error("Invalid targets");};
 requireValid(Array.isArray(data?.weapons)&&Array.isArray(data.curios)&&data.weapons.length<=60&&data.curios.length<=40);
 const arch=x=>{requireValid(ARCH_OPTIONS.some(a=>a[0]===x.archetype));return x.archetype;};
 const weapons=data.weapons.map(x=>{
  requireValid(text(x.name_contains,60)&&(!x.mark_contains||text(x.mark_contains,20))&&Array.isArray(x.dumps)&&x.dumps.length&&x.dumps.length<=3&&x.dumps.every(s=>text(s,30)));
  const w={archetype:arch(x),name_contains:x.name_contains.trim().toLowerCase(),dumps:[...new Set(x.dumps.map(d=>d.trim()))].sort()};
  if(x.mark_contains)w.mark_contains=x.mark_contains.trim().toLowerCase();
  return w;
 });
 const curios=data.curios.map(x=>{
  const c={archetype:arch(x),stat_contains:x.stat_contains,max_owned_count:x.max_owned_count??1};
  requireValid(Number.isInteger(c.max_owned_count)&&c.max_owned_count>=1&&c.max_owned_count<=3);
  if(c.stat_contains==="stamina"){
   requireValid(x.min_stamina===3&&(x.min_power==null||[76,78].includes(x.min_power)));
   c.min_stamina=3;
  }else{
   requireValid((c.stat_contains==="health"&&[20,21].includes(x.min_pct))||(c.stat_contains==="toughness"&&[16,17].includes(x.min_pct)));
   c.min_pct=x.min_pct;
  }
  return c;
 });
 const unique=[], stamina=new Map();
 for(const c of curios){
  if(c.stat_contains==="stamina"){
   const prev=stamina.get(c.archetype);
   if(prev){prev.max_owned_count=Math.max(prev.max_owned_count,c.max_owned_count);continue;}
   stamina.set(c.archetype,c);
  }
  unique.push(c);
 }
 return {weapons,curios:unique};
}
function transferStatus(msg,failed=false){
 const st=document.getElementById("modal-status");
 st.textContent=msg;st.style.color=failed?"var(--red)":"var(--gold)";
}
document.getElementById("export-targets").onclick=()=>{
 try{
  const data={version:1,...shareTargets(draftTargets)};
  const a=document.createElement("a");
  a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  a.download="Darktide-Arsenal-targets.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
  transferStatus("Kişisel notlar hariç aktarıldı");
 }catch{transferStatus("Geçersiz hedef listesi",true);}
};
const targetFile=document.getElementById("target-file");
document.getElementById("import-targets").disabled=!LIVE_MODE;
document.getElementById("import-targets").onclick=()=>targetFile.click();
targetFile.onchange=async()=>{
 const file=targetFile.files[0],old=draftTargets;
 targetFile.value="";
 if(!file||!LIVE_MODE)return;
 try{
  if(file.size>65536)throw Error();
  const raw=JSON.parse(await file.text());
  if(raw.version!==1||draftTargets!==old)throw Error();
  const input=shareTargets(raw),current=shareTargets(old);
  const merged={weapons:old.weapons.slice(),curios:old.curios.slice()};
  for(const group of ["weapons","curios"]){
   const key=x=>JSON.stringify({...x,max_owned_count:undefined}).toLowerCase();
   const keys=new Set(current[group].map(key));
   for(const item of input[group]){
    if(keys.has(key(item)))continue;
    keys.add(key(item));merged[group].push(item);
   }
  }
  shareTargets(merged);
  if(new Blob([JSON.stringify(merged)]).size>65536)throw Error();
  if(merged.weapons.length+merged.curios.length===old.weapons.length+old.curios.length)return transferStatus("Yeni hedef yok");
  draftTargets=merged;renderTargetDraft();markDirty();
 }catch{transferStatus("Geçersiz hedef listesi",true);}
};


const linkStrings={
en:"Off|Enabled|Paused in game|Rate limited or offline · automatic retry|Session expired|Account mismatch or invalid session|Enable|Disconnect and erase|Your own Atoma session JSON|Game closed · tab open. Unofficial access is unsupported by Fatshark. Your session can grant account access. Arsenal encrypts it on this PC and only contacts Fatshark for shop data and renewal. Never share it.|Sync your characters first and check your session.",
tr:"Kapalı|Açık|Oyunda duraklatıldı|Sınır veya bağlantı sorunu · tekrar denenecek|Oturum sona erdi|Hesap uyuşmuyor veya oturum geçersiz|Etkinleştir|Bağlantıyı kes ve sil|Kendi Atoma oturumun (JSON)|Oyun kapalı, sekme açıkken çalışır. Fatshark bu erişimi desteklemiyor. Oturumun hesabına erişim sağlayabilir. Bu bilgisayarda şifrelenir. Yalnızca mağaza ve oturum yenileme için Fatshark’a bağlanılır. Kimseyle paylaşma.|Önce karakterlerini eşitle ve oturumunu kontrol et.",
de:"Aus|Ein|Im Spiel pausiert|Limit oder offline · neuer Versuch folgt|Sitzung abgelaufen|Konto oder Sitzung ungültig|Aktivieren|Trennen und löschen|Eigene Atoma-Sitzung (JSON)|Spiel geschlossen, Tab offen. Von Fatshark nicht unterstützt. Die Sitzung gewährt ggf. Kontozugriff. Lokal verschlüsselt, nur für Shops und Erneuerung bei Fatshark. Geheim halten.|Erst Charaktere synchronisieren und Sitzung prüfen.",
fr:"Désactivé|Activé|En pause en jeu|Limite ou hors ligne · nouvel essai prévu|Session expirée|Compte ou session incorrect|Activer|Déconnecter et effacer|Votre session Atoma (JSON)|Jeu fermé, onglet ouvert. Accès non pris en charge par Fatshark. La session peut donner accès au compte. Chiffrée sur ce PC, uniquement pour les boutiques et le renouvellement chez Fatshark. Ne la partagez pas.|Synchronisez vos personnages et vérifiez la session.",
es:"Desactivado|Activo|En pausa durante el juego|Límite o sin conexión · se reintentará|Sesión caducada|Cuenta o sesión incorrecta|Activar|Desconectar y borrar|Tu sesión de Atoma (JSON)|Juego cerrado, pestaña abierta. Sin soporte de Fatshark. La sesión puede dar acceso a tu cuenta. Se cifra en el PC y solo se usa con Fatshark para las tiendas y la renovación. No la compartas.|Sincroniza personajes y revisa la sesión.",
it:"Disattivato|Attivo|In pausa in gioco|Limite o offline · nuovo tentativo previsto|Sessione scaduta|Account o sessione non validi|Attiva|Disconnetti e cancella|La tua sessione Atoma (JSON)|Gioco chiuso, scheda aperta. Accesso non supportato da Fatshark. La sessione può dare accesso al tuo account. Cifrata sul PC e usata solo con Fatshark per negozi e rinnovo. Non condividerla.|Sincronizza i personaggi e verifica la sessione.",
"pt-BR":"Desligado|Ativo|Pausado no jogo|Limite ou sem conexão · nova tentativa automática|Sessão expirada|Conta ou sessão inválida|Ativar|Desconectar e apagar|Sua sessão Atoma (JSON)|Jogo fechado, aba aberta. Sem suporte da Fatshark. A sessão pode dar acesso à conta. Criptografada no PC, usada só com a Fatshark para lojas e renovação. Não compartilhe.|Sincronize personagens e confira a sessão.",
pl:"Wyłączone|Włączone|Wstrzymano w grze|Limit lub brak sieci · próba automatyczna|Sesja wygasła|Błędne konto lub sesja|Włącz|Rozłącz i usuń|Twoja sesja Atoma (JSON)|Gra zamknięta, karta otwarta. Brak wsparcia Fatshark. Sesja może dać dostęp do konta. Szyfrowana na tym komputerze i używana tylko do sklepów i odnowienia w Fatshark. Nie udostępniaj jej.|Zsynchronizuj postacie i sprawdź sesję.",
ru:"Выкл.|Вкл.|На паузе в игре|Лимит или нет сети · будет повтор|Сессия истекла|Неверный аккаунт или сессия|Включить|Отключить и удалить|Ваша сессия Atoma (JSON)|Игра закрыта, вкладка открыта. Fatshark не поддерживает этот способ. Сессия может дать доступ к аккаунту. Шифруется на ПК, используется только для магазинов и продления через Fatshark. Не передавайте её.|Синхронизируйте персонажей и проверьте сессию.",
zh:"已关闭|已启用|游戏中暂停|限流或离线 · 将自动重试|会话已过期|账号不匹配或会话无效|启用|断开并清除|你自己的 Atoma 会话 (JSON)|关闭游戏并保持标签页打开。Fatshark 不支持此接入方式。会话可授予账号访问权限，已在本机加密，仅用于向 Fatshark 查询商店和续期。切勿分享。|请先同步角色并检查会话。",
ko:"꺼짐|켜짐|게임 중 일시 중지|요청 제한 또는 오프라인 · 자동 재시도|세션 만료|계정 불일치 또는 잘못된 세션|활성화|연결 해제 및 삭제|본인의 Atoma 세션 (JSON)|게임 종료 후 탭을 열어 두세요. Fatshark가 지원하지 않는 방식입니다. 세션은 계정 접근 권한을 줄 수 있습니다. 이 PC에 암호화되며 Fatshark 상점 조회와 갱신에만 사용됩니다. 공유하지 마세요.|캐릭터 동기화 후 세션을 확인하세요.",
ja:"オフ|オン|ゲーム中は一時停止|制限またはオフライン · 自動再試行|セッション期限切れ|アカウント不一致または無効なセッション|有効化|切断して削除|自分の Atoma セッション (JSON)|ゲームを閉じてタブを開いたままにします。Fatshark のサポート対象外です。アカウントへのアクセス権を含むため共有禁止。この PC で暗号化し、Fatshark へのショップ照会と更新にのみ使用します。|キャラクターを同期し、セッションを確認してください。"
};
const linkBox=document.getElementById("shop-link"), linkKey=document.getElementById("shop-session"),linkBtn=document.getElementById("shop-toggle");
const shopOpen=document.getElementById("shop-open"), shopProgress=document.getElementById("shop-progress");
let linkState={enabled:false,state:"off"},linkError=false,linkBusy=false;
function placeShopPanel(){
 if(linkBox.hidden)return;
 const r=shopOpen.getBoundingClientRect();
 linkBox.style.left=Math.max(8, Math.min(r.left, innerWidth-linkBox.offsetWidth-8))+"px";
 linkBox.style.top=r.bottom+6+"px";
 linkBox.style.maxHeight=Math.max(84,innerHeight-r.bottom-14)+"px";
}
function setShopPanel(open){
 linkBox.hidden=!open;
 shopOpen.setAttribute("aria-expanded",String(open));
 if(open)placeShopPanel();
 else linkKey.value="";
}
shopOpen.classList.toggle("hidden",!LIVE_MODE);
shopOpen.onclick=()=>setShopPanel(linkBox.hidden);
document.addEventListener("click",e=>{
 if(!linkBox.hidden && !linkBox.contains(e.target) && !shopOpen.contains(e.target))setShopPanel(false);
});
document.addEventListener("keydown",e=>{
 if(e.key==="Escape" && !linkBox.hidden){setShopPanel(false);shopOpen.focus();}
});
window.addEventListener("resize",placeShopPanel);
function paintLink(data){
 if(data)linkState=data;
 const t=(linkStrings[language]||linkStrings.en).split("|");
 const st=["off","on","game","wait","expired","blocked"].indexOf(linkState.state);
 const tr=language==="tr";
 const word=(turkish,english)=>tr?turkish:phrase(english);
 const progress=linkState.progress;
 const date=linkState.next_scan && new Date(linkState.next_scan*1000);
 const time=date?formatPanelClock(date):"";
 const label=progress?word("Taranıyor","Scanning"):t[Math.max(st,0)];
 const detail=progress ? label+" · "+progress.done+" / "+progress.total+" "+word("mağaza","stores")
  : time && st===3 ? word("Yeniden deneme","Retry at")+" "+time
  : time && st===1 ? word("Sonraki deneme","Next attempt")+" ~"+time : label;
 shopProgress.textContent=detail;
 shopOpen.textContent=progress?"Atoma · "+progress.done+"/"+progress.total:"Atoma";
 shopOpen.title="Atoma · "+detail;
 shopOpen.setAttribute("aria-label",shopOpen.title);
 shopOpen.toggleAttribute("data-running",Boolean(progress));
 shopOpen.classList.toggle("btn-gold",Boolean(linkState.enabled));
 linkBox.querySelector("p").textContent=t[9];
 linkKey.hidden=linkState.enabled;
 linkKey.placeholder=t[8];linkKey.setAttribute("aria-label",t[8]);
 linkBtn.textContent=t[linkState.enabled?7:6];
 linkBox.querySelector("small").textContent=linkError?t[10]:"";
}
linkBtn.onclick=async()=>{
 if(linkBusy)return;
 linkBusy=linkBtn.disabled=true;
 linkError=false;
 try{
   const payload={enabled:!linkState.enabled};
   if(payload.enabled){
     const raw=JSON.parse(linkKey.value);
     const {Sub,AccessToken,RefreshToken}=typeof raw==="string"?JSON.parse(raw):raw;
     payload.session={Sub,AccessToken,RefreshToken};
   }
   linkKey.value="";
   const r=await fetch("/api/shop-link",{method:"POST",cache:"no-store",headers:{"X-Panel-Token":window.PANEL_TOKEN,"Content-Type":"application/json"},body:JSON.stringify(payload)});
   if(!r.ok)throw Error();
   paintLink(await r.json());
   refreshLiveStatus();
 }catch{linkError=true;paintLink();}
 finally{linkKey.value="";linkBusy=linkBtn.disabled=false;}
};
paintLink();

function initNotificationSettings(){
  const button=document.getElementById("btn-notifications");
  const menu=document.getElementById("notification-settings");
  const sound=document.getElementById("alert-on");
  const slider=document.getElementById("alert-level");
  const amount=menu.querySelector("output");
  const visual=document.getElementById("visual-on");
  const available=LIVE_MODE && window.ARSENAL_ARMOURY_SOUND===true;
  let dragging=false;
  button.disabled=!LIVE_MODE;
  sound.disabled=!available;
  document.getElementById("armoury-sound-missing").hidden=!LIVE_MODE || available;

  function syncControls(){
    sound.checked=available && alertPrefs.sound!==false;
    visual.checked=alertPrefs.visual!==false;
    if(!dragging)slider.value=alertPrefs.alert_volume??100;
    slider.disabled=!sound.checked;
    amount.textContent=slider.value+"%";
    button.toggleAttribute("data-muted",!visual.checked && (!sound.checked || Number(slider.value)===0));
  }
  function placeMenu(){
    if(menu.hidden)return;
    const bounds=button.getBoundingClientRect();
    menu.style.top=bounds.bottom+7+"px";
    menu.style.left=Math.max(8,Math.min(innerWidth-8,bounds.right)-menu.offsetWidth)+"px";
    menu.style.maxHeight=Math.max(60,innerHeight-bounds.bottom-15)+"px";
  }
  function toggle(open){
    menu.hidden=!open;
    button.setAttribute("aria-expanded",String(open));
    if(open)placeMenu();
  }
  button.onclick=()=>toggle(menu.hidden);
  window.addEventListener("resize",placeMenu);
  window.addEventListener("arsenal:notifications",syncControls);
  document.addEventListener("click",event=>{
    if(!menu.hidden && !menu.contains(event.target) && !button.contains(event.target))toggle(false);
  });
  document.addEventListener("keydown",event=>{
    if(event.key==="Escape" && !menu.hidden){toggle(false);button.focus();}
  });
  sound.onchange=()=>{
    const volume=Number(slider.value) || (sound.checked ? 100 : 0);
    saveAlerts({sound:sound.checked,alert_volume:volume});
  };
  slider.oninput=()=>{
    dragging=true;
    amount.textContent=slider.value+"%";
  };
  slider.onchange=()=>{
    dragging=false;
    saveAlerts({alert_volume:Number(slider.value)});
  };
  visual.onchange=()=>saveAlerts({visual:visual.checked});
  syncControls();
}
initNotificationSettings();

