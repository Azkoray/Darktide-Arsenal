const langButton = document.getElementById("lang-switch");
const langList = document.getElementById("lang-list");
const locales = JSON.parse(document.getElementById("locales").textContent);
const available = code => code==="en" || code==="tr" || Object.hasOwn(locales,code);
let language = "en";
try {const code=localStorage.getItem("arsenal.lang");if(available(code))language=code;}catch{}
const phrase = key => locales[language]?.[key] || key;
const clockControl = document.getElementById("clock-format");
const clockKey = "arsenal.clockFormat";
let clockFormat = "24";
try {if(localStorage.getItem(clockKey)==="12")clockFormat="12";}catch{}
const clockRenderers=new Map();
function formatPanelClock(date, seconds=false, timeZone){
  const key=[language,clockFormat,seconds,timeZone].join("|");
  if(!clockRenderers.has(key)){
    clockRenderers.set(key,new Intl.DateTimeFormat(language,{
      hour:"2-digit",minute:"2-digit",...(seconds?{second:"2-digit"}:{}),
      hourCycle:clockFormat==="12"?"h12":"h23",timeZone
    }));
  }
  return clockRenderers.get(key).format(date);
}
function formatPanelTimestamp(value){
  if(typeof value!=="string")return "";
  const match=/^(\d{4}-\d{2}-\d{2})[ T]([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$/.exec(value);
  if(!match)return value;
  // Snapshot stamps are already in the player's local wall clock.
  const date=new Date(match[1]+"T"+match[2]+":"+match[3]+":"+(match[4]??"00")+"Z");
  return Number.isFinite(date.getTime()) ? match[1]+" "+formatPanelClock(date,Boolean(match[4]),"UTC") : value;
}
function renderPanelTimes(root=document){
  for(const el of root.querySelectorAll("[data-panel-time]")){
    const label=formatPanelTimestamp(el.dataset.panelTime);
    if(el.textContent!==label)el.textContent=label;
  }
}
function applyClockFormat(value){
  clockFormat=value==="12"?"12":"24";
  clockControl.value=clockFormat;
  renderPanelTimes();
  updateCountdown();
  paintLink();
  renderDockTargets();
}
const dictionary = new Map(document.getElementById("english").textContent.trim().split(/\r?\n/).map(line=>line.split("|")));
function translate(s) {
  if(language==="tr" || !s) return s;
  const key=s.trim();
  if(dictionary.has(key)) return s.replace(key,()=>phrase(dictionary.get(key)));
  if(/^Bu rotasyonda .* için eşleşen eşya yok\.$/.test(key))
    return phrase("No matches this rotation")+" · "+key.replace(/^Bu rotasyonda | için eşleşen eşya yok\.$/g,"").replace("Yakın",phrase("Melee")).replace("Uzak",phrase("Ranged")).replace("nadir roll",phrase("Rare"));
  if(/^Oyun kapalı ve Web API/.test(key)) return phrase("Connect your account for hourly scans when the game is closed.");
  if(/^Atoma oturum süresi/.test(key)) return phrase("Session expired. Showing saved data. Reconnect to resume.");
  if(/^Web API şu an/.test(key)) return phrase("Web API unavailable. Showing saved game data.");
  if(/^Karakter listesi doğrulanamadı/.test(key)) return phrase("Using last known characters. Changes may be missing.");
  const t=phrase;
  return s.replace(/(\d\d:\d\d) Rotasyonu • Yenilenmeye/,"$1 "+t("rotation • Resets in"))
    .replace(/(\d+|--) dk\b/g,"$1 "+t("min"))
    .replace(/^Bağlantı: Aktif/,t("Connection")+": "+t("Active")).replace(/^Bağlantı: Yenilenmeli/,t("Connection")+": "+t("Refresh needed"))
    .replace(/^Hedef: (\d+) adet/,t("TARGET")+": $1").replace(/^(\d+) Adet/,"$1")
    .replace(/(\d+) gizli/g,"$1 "+t("hidden"))
    .replace(/^(HEDEF|DİĞER) (.*)/,(_,k,n)=>t(dictionary.get(k))+" "+n)
    .replace(/^Toplam /,t("Total")+" ").replace(/^5 Stat Dağılımı \(Mevcut → Max 500 Potansiyel\) • Toplam:/,t("5 Stats")+" "+t("(Current → Max at 500) • Total:"))
    .replace(/^Curio Detayı • Ana Stat:/,t("Curio Details")+" "+t("• Main Stat:")).replace(/^Nadirlik:/,t("Rarity:"))
    .replace(/^Aynı sınıftaki karakterler arasında en düşük sayı. /,t("Lowest count across this class.")+" ").replace("Son envanter kaydı:",t("Last inventory:"))
    .replace(" · Güncel"," · "+t("Current")).replace(" · Son kayıt"," · "+t("Saved")).replace("Kayıt yok",t("No record"))
    .replace(/Aşırı Nadir/g,t("ULTRA RARE")).replace(/\bNadir\b/g,t("Rare")).replace("Önerilen Dump",t("Recommended Dump"))
    .replace("Henüz değerlendirilmedi",t("Not rated yet")).replace("✓ Envanterde Var",t("✓ Owned")).replace("✓ Envanterde",t("✓ Owned"))
    .replace("Envanterden Yüksek Roll",t("Better than owned")).replace("Taranamayan mağazalar:",t("Unavailable stores:")).replace("Yalnızca taranan mağazalar listeleniyor.",t("Showing successful scans only."))
    .replace("Token bağlantısı gerekli",t("Connection required")).replace("Otomasyon kapalı veya eksik",t("Check scan settings")).replace("Oyun açık · mod sinyali bekleniyor",t("Waiting for mod signal"))
    .replace(/^Oyun Modu \(/,t("Game mod:").replace(/[:：]$/,"")+" (").replace(/^Hata: /,t("Error")+": ").replace(/^ADIM /,t("STEP")+" ");
}
const originals = new WeakMap();
function localize(node) {
  if(node.nodeType===3) {
    if(!node.data.trim() || node.parentElement?.closest("script,style,textarea,code,[translate=no],.cls-sub,#inventory-status-list .inventory-row span:first-child,#tm-account")) return;
    const last=originals.get(node);
    const source=last?.rendered===node.data?last.source:node.data;
    const rendered=translate(source);
    if(rendered!==node.data){originals.set(node,{source,rendered});node.data=rendered;}
    return;
  }
  if(node.nodeType!==1 || node.matches("script,style,svg,textarea,[translate=no]")) return;
  for(const a of ["title","placeholder","aria-label"]){
    if(!node.hasAttribute(a)) continue;
    const prev=originals.get(node)||{};
    const value=node.getAttribute(a);
    const source=prev[a]?.rendered===value?prev[a].source:value;
    const rendered=translate(source);
    if(value!==rendered){prev[a]={source,rendered}; originals.set(node,prev);node.setAttribute(a,rendered);}
  }
  node.childNodes.forEach(localize);
}
function setLanguage(code){
  if(!available(code))code="en";
  language=code;
  document.documentElement.lang=code;
  const opt=langList.querySelector('[data-lang="'+code+'"]');
  langButton.replaceChildren(opt.firstElementChild.cloneNode(true),opt.lastElementChild.textContent+" ▾");
  langButton.title=code==="tr"?"Dil seç":code==="en"?"Choose language":phrase("Language");
  for(const b of langList.querySelectorAll("[data-lang]")) b.setAttribute("aria-pressed",String(b===opt));
  document.querySelector("#clock-preference label").textContent=language==="tr"?"Saat biçimi":phrase("Time format");
  for(const option of clockControl.options){
    option.textContent=language==="tr"?option.value+" saat":phrase(option.value+" h");
  }
  localize(document.body);
  applyClockFormat(clockFormat);
}
function toggleLanguage(open){
  langList.hidden=!open;langButton.setAttribute("aria-expanded",String(open));
  if(open){
    langList.style.maxHeight=Math.max(80,Math.min(400,innerHeight-langButton.getBoundingClientRect().bottom-16))+"px";
    langList.style.right="0";
    const active=langList.querySelector('[aria-pressed=true]');
    langList.scrollTop=Math.max(0,active.offsetTop-langList.clientHeight/2);
    const x=langList.getBoundingClientRect().left;
    if(x<8)langList.style.right=(x-8)+"px";
  }
}
let languageQueue=Promise.resolve();
function saveModLanguage(code){
  if(!window.PANEL_TOKEN || !available(code))return;
  languageQueue=languageQueue.catch(()=>{}).then(async()=>{
    if(code!==language)return;
    const r=await fetch("/api/language",{method:"POST",keepalive:true,
      headers:{"Content-Type":"application/json","X-Panel-Token":window.PANEL_TOKEN},
      body:JSON.stringify(code)});
    if(!r.ok)throw Error("language");
    window.ARSENAL_LANGUAGE=code;
  }).catch(()=>console.warn("Arsenal: could not save game language"));
}
function startLanguage(){
  for(const opt of langList.querySelectorAll("[data-lang]")) if(!available(opt.dataset.lang))opt.remove();
  if(available(window.ARSENAL_LANGUAGE)){
    try{if(!available(localStorage.getItem("arsenal.lang")))language=window.ARSENAL_LANGUAGE;}catch{language=window.ARSENAL_LANGUAGE;}
  }
  setLanguage(language);
  if(!window.ARSENAL_LANGUAGE && language!=="en")saveModLanguage(language);
  new MutationObserver(records=>{
    for(const r of records){
      if(r.type==="childList") r.addedNodes.forEach(localize);
      else localize(r.target);
    }
  }).observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:["title","placeholder","aria-label"]});
  langButton.onclick=()=>toggleLanguage(langList.hidden);
  clockControl.onchange=()=>{
    applyClockFormat(clockControl.value);
    try{localStorage.setItem(clockKey,clockFormat);}catch{}
  };
  window.addEventListener("storage",e=>{
    if(e.key===clockKey || e.key===null)applyClockFormat(e.newValue);
  });
  langList.onclick=e=>{
    const b=e.target.closest("[data-lang]");
    if(!b)return;
    setLanguage(b.dataset.lang);
    saveModLanguage(language);
    try{localStorage.setItem("arsenal.lang",language);}catch{}
    toggleLanguage(false);langButton.focus();
    if(document.querySelector("#search-box")?.value) document.querySelector("#search-box").dispatchEvent(new Event("input"));
  };
  document.addEventListener("click",e=>{if(!e.target.closest(".language"))toggleLanguage(false)});
  document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!langList.hidden){toggleLanguage(false);langButton.focus()}});
}
