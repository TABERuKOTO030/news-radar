'use strict';
const C=window.NR_CONFIG, $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const zhTitle=it=>it.title_zh||it.title;
const zhSum=it=>(it.note_zh&&(it.tier==='A'||it.kind==='x')?it.note_zh:null)||it.summary_zh||((it.note&&(it.tier==='A'||it.kind==='x'))?it.note:(it.summary&&it.summary!==it.title?it.summary:''));
const hasOrig=it=>!!(it.title_zh&&it.title_zh!==it.title);
const LS={get(k,d){try{const v=localStorage.getItem('nr2_'+k);return v==null?d:JSON.parse(v)}catch(e){return d}},set(k,v){try{localStorage.setItem('nr2_'+k,JSON.stringify(v))}catch(e){}}};
const S={wl:LS.get('wl',['BTC','ETH','ZEC','NVDA','MU']),kw:LS.get('kw',['FOMC','CPI','NFP|nonfarm|payrolls','降息|rate cut','ETF','SEC','tariff|关税','Powell']),
  iv:LS.get('iv',60),win:LS.get('win',24),calm:LS.get('calm',false),quiet:LS.get('quiet',{on:false,s:1,e:7}),
  cat:'all',tier:'R',hit:false,maj:false,q:'',shown:60,tvIdx:0};
let D=null,SEEN=new Set(LS.get('seen',[])),NEW=new Set(),first=!SEEN.size,lastGen=0,timer=null;

/* 东京时间 */
const fT=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Tokyo',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const tk=ts=>fT.format(new Date(ts*1000));
const ago=ts=>{const d=Date.now()/1000-ts;return d<60?'刚刚':d<3600?Math.floor(d/60)+' 分钟前':d<86400?Math.floor(d/3600)+' 小时前':Math.floor(d/86400)+' 天前'};
const toast=(t,ms=2600)=>{const el=$('#toast');el.textContent=t;el.hidden=false;clearTimeout(el._t);el._t=setTimeout(()=>el.hidden=true,ms)};
const press=el=>{if(!el)return;el.classList.remove('press');void el.offsetWidth;el.classList.add('press')};

/* 匹配 */
const rx=s=>s.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
function matchers(){
  S._w=S.wl.map(sym=>{const al=((D&&D.aliases&&D.aliases[sym])||[]).filter(a=>a&&a.length>=3);
    return{sym,sr:new RegExp('(^|[^A-Za-z0-9])\\$?'+rx(sym)+'(?![A-Za-z0-9])'),ar:al.length?new RegExp(al.map(a=>/^[\x00-\x7f]+$/.test(a)?'\\b'+rx(a)+'\\b':rx(a)).join('|'),'i'):null}});
  S._k=S.kw.map(k=>{const a=k.split('|').map(x=>x.trim()).filter(Boolean);return{label:a[0],re:new RegExp(a.map(x=>/^[\x00-\x7f]+$/.test(x)?'\\b'+rx(x)+'\\b':rx(x)).join('|'),'i')}}).filter(m=>m.label);
  if(D)D.items.forEach(i=>delete i._h);
}
function hits(it){if(it._h)return it._h;const t=it.title+' '+(it.title_zh||'')+' '+(it.summary||'')+' '+(it.summary_zh||'');const h=[];
  S._w.forEach(m=>{if(m.sr.test(t)||(m.ar&&m.ar.test(t)))h.push(m.sym)});S._k.forEach(m=>{if(m.re.test(t))h.push(m.label)});return it._h=[...new Set(h)]}
const wlHit=it=>hits(it).some(h=>S.wl.includes(h));

/* 过滤 */
const RANK={A:0,B:1,C:2};
function visible(){
  if(!D)return[];const cut=Date.now()/1000-S.win*3600,q=S.q.trim().toLowerCase();
  return D.items.filter(it=>{
    if(it.ts<cut&&!(S.win>=168&&it.tier==='A'))return false;
    if(S.win>=168&&it.tier!=='A'&&it.ts<Date.now()/1000-72*3600)return false;
    if(S.cat!=='all'&&!it.cats.includes(S.cat))return false;
    if(S.tier==='A'&&it.tier!=='A')return false;
    if(S.tier==='R'&&it.tier==='C'&&!wlHit(it)&&!it.major)return false;
    if(S.hit&&!hits(it).length)return false;
    if(S.maj&&!it.major)return false;
    if(q&&!(it.title+' '+(it.title_zh||'')+' '+it.pub+' '+(it.summary||'')+' '+(it.summary_zh||'')).toLowerCase().includes(q))return false;
    return true});
}
function credTag(it){
  const web=it.confirms.filter(c=>c.kind!=='x'),xs=it.confirms.length-web.length,n=web.length;
  const xp=xs?` +${xs}条X佐证`:'';
  if(it.tier==='A'&&it.kind!=='x')return['','官方原文'+xp];
  if(n>=3)return['cf',n+'家来源交叉确认'+xp];
  if(n===2)return['cf2','2家来源交叉确认'+xp];
  if(xs&&it.kind!=='x')return['cf2','1家来源'+xp];
  return it.tier==='B'?['','单一权威来源']:['single','单一来源·谨慎'];
}
const TN={A:'官方',B:'媒体',C:'线索'},CN={stocks:'美股',crypto:'币圈',macro:'宏观'};
function card(it,pop){
  const [cc,ct]=credTag(it),h=hits(it),multi=it.confirms.length>1,isNew=NEW.has(it.id);
  const confs=multi?`<div class="confs" id="c-${it.id}">${it.confirms.map(c=>`<div><span class="tb ${c.kind==='x'?'X':c.tier}">${c.kind==='x'?'X':c.tier}</span><a href="${esc(c.link)}" target="_blank" rel="noopener noreferrer">${esc(c.pub)}</a><span class="muted">${tk(c.ts)}</span></div>`).join('')}</div>`:'';
  const sum=zhSum(it);
  const orig=hasOrig(it)?`<button type="button" class="orig-btn" data-orig="${it.id}">原文</button><div class="orig" id="o-${it.id}">${esc(it.title)}</div>`:'';
  return `<article class="card t${it.tier}${it.major?' major':''}${pop?' pop':''}" data-id="${it.id}">
    <div class="cb ${it.tier}">${it.tier}<small>${TN[it.tier]}</small></div>
    <div class="cbody"><div class="ctop">${isNew?'<span class="newdot">NEW</span>':''}<span class="pub">${esc(it.pub)}</span><span>${tk(it.ts)} · ${ago(it.ts)}</span></div>
    <a class="ctitle" href="${esc(it.link)}" target="_blank" rel="noopener noreferrer">${esc(zhTitle(it))}</a>${orig}
    <div class="tags">${it.major?`<span class="tg maj">🔔 重大 · ${esc(it.major)}</span>`:''}${it.kind==='x'?'<span class="tg x">X</span>':''}${it.cats.map(c=>`<span class="tg ${c}">${CN[c]||c}</span>`).join('')}${h.map(x=>`<span class="tg hit">★ ${esc(x)}</span>`).join('')}${ct?`<span class="tg ${cc}" ${multi?`data-c="${it.id}"`:''}>${ct}${multi?' ▾':''}</span>`:''}</div>
    ${sum?`<div class="sum">${esc(String(sum).slice(0,180))}</div>`:''}${confs}</div></article>`;
}
function renderFeed(popIds){
  const arr=visible();
  if(!arr.length){$('#feed').innerHTML=`<div class="empty">${D?'这个频道暂时没有符合条件的消息，换个频道或放宽可信度试试。':'信号接收中…'}</div>`;return}
  $('#feed').innerHTML=arr.slice(0,S.shown).map(it=>card(it,popIds&&popIds.has(it.id))).join('')+(arr.length>S.shown?`<button class="more" id="more">再看 ${Math.min(60,arr.length-S.shown)} 条（共 ${arr.length}）</button>`:'');
}

/* 电视屏幕 */
function tvList(){
  if(!D)return[];const now=Date.now()/1000;
  const pool=visible().filter(it=>now-it.ts<36*3600);
  const ab=i=>i.confirms.filter(c=>c.kind!=='x'&&c.tier!=='C').length;const maj=pool.filter(i=>i.major),strong=pool.filter(i=>!i.major&&i.kind!=='x'&&(i.tier==='A'||ab(i)>=2||(i.tier==='B'&&wlHit(i))));
  const list=[...maj,...strong];
  return (list.length?list:pool).slice(0,8);
}
function tune(){const s=$('#screen');s.classList.remove('tune');void s.offsetWidth;s.classList.add('tune');
  const k=$('#knob1');k._r=(k._r||0)+60;k.style.transform=`rotate(${k._r}deg)`}
function renderTV(anim){
  const L=tvList(),chn={all:'1 · 全部',stocks:'2 · 美股',crypto:'3 · 币圈',macro:'4 · 宏观'}[S.cat];
  $('#ch').textContent='CH '+chn;
  if(!L.length){$('#scrTitle').textContent='这个频道暂时没有信号';$('#scrTag').textContent='—';$('#scrMeta').textContent='';return}
  S.tvIdx=(S.tvIdx+L.length)%L.length;const it=L[S.tvIdx];
  if(anim)tune();
  const set=()=>{
    $('#scrTag').textContent=(it.major?'🔔 重大 · '+it.major:(it.tier==='A'?'A · 官方一手':it.tier==='B'?'B · 权威媒体':'C · 线索'))+`  ${S.tvIdx+1}/${L.length}`;
    const t=$('#scrTitle');t.textContent=zhTitle(it);t.href=it.link;
    $('#scrMeta').textContent=`${it.pub} · ${tk(it.ts)} 东京 · ${ago(it.ts)}`;
  };
  anim?setTimeout(set,180):set();
}
let tvTimer=null;
function tvAuto(){clearInterval(tvTimer);tvTimer=setInterval(()=>{if(document.hidden)return;S.tvIdx++;renderTV(true)},9000)}

/* 行情/侧栏 */
const fP=p=>p>=1000?p.toLocaleString('en-US',{maximumFractionDigits:1}):p>=100?p.toFixed(2):p>=1?p.toFixed(3):p.toFixed(5);
const fU=v=>v>=1e9?'$'+(v/1e9).toFixed(2)+'B':'$'+(v/1e6).toFixed(1)+'M';
function renderInfo(){
  const P=D.prices||[];
  $('#ticks').innerHTML=P.map(p=>p.na?`<div class="tick"><div class="s">${esc(p.sym)}</div><div class="p muted">—</div></div>`:
    `<div class="tick"><div class="s">${esc(p.sym)}<i>${D.kinds&&D.kinds[p.sym]==='stock'?'美股永续':'永续'}</i></div><div class="p">${fP(p.last)}</div>
     <div class="c ${p.chg>=0?'up':'down'}">${p.chg>=0?'+':''}${p.chg.toFixed(2)}% <span class="muted">24h</span></div>
     <div class="f">${p.chg15!=null?`15分 ${p.chg15>=0?'+':''}${p.chg15.toFixed(2)}%<br>`:''}${p.funding!=null?`费率 ${p.funding>=0?'+':''}${p.funding.toFixed(4)}%<br>`:''}${p.oi_usd!=null?'持仓 '+fU(p.oi_usd):''}</div></div>`).join('');
  const newsCrawl=visible().slice(0,8).map(i=>`<b>${esc(i.pub)}</b>${esc(zhTitle(i))}`).join('');
  $('#crawl').innerHTML=P.filter(p=>!p.na).map(p=>`<b>${esc(p.sym)}</b>${fP(p.last)} <span class="${p.chg>=0?'up':'down'}">${p.chg>=0?'▲':'▼'}${Math.abs(p.chg).toFixed(2)}%</span>`).join('')+(D.fng?`<b>情绪</b>${D.fng.value}`:'')+(newsCrawl?newsCrawl:'');
  if(D.fng){const v=D.fng.value,zh=v<=24?'极度恐慌':v<=44?'恐慌':v<=55?'中性':v<=75?'贪婪':'极度贪婪';
    $('#fng').innerHTML=`<h3>情绪指数 · 币圈</h3><div class="fngv">${v} <span class="muted">${zh}</span></div><div class="fngbar"><b style="left:${v}%"></b></div><div class="muted" style="font-size:11px;margin-top:6px">alternative.me · 第三方指标</div>`}
  $('#cal').innerHTML=(D.cal||[]).length?D.cal.slice(0,5).map(e=>`<div class="ev"><i class="${e.impact==='High'?'':'m'}"></i><time>${tk(e.ts)}</time><span>${esc(e.title)}${e.forecast?` <span class="muted">预期 ${esc(e.forecast)}</span>`:''}</span></div>`).join('')+'<div class="muted" style="font-size:11px;margin-top:4px">美联储事件来自官方日历；其余来自 ForexFactory（第三方）</div>':'<span class="muted">近期没有高影响的美国事件</span>';
  const M=D.majors||[];
  $('#majors').innerHTML=M.length?M.slice(0,8).map(m=>`<a class="mj" href="${esc(m.link)}" target="_blank" rel="noopener noreferrer"><b>${esc(m.reason)} · ${tk(m.ts)}</b>${esc(m.title)}</a>`).join(''):'<span class="muted">近 3 天没有触发重大规则的消息（规则很保守，这是正常的）</span>';
  const now=Date.now()/1000;
  $('#srcs').innerHTML=(D.sources||[]).slice().sort((a,b)=>a.tier.localeCompare(b.tier)).map(s=>{const stale=s.ok&&s.newest&&now-s.newest>72*3600;
    return `<div title="${esc(s.ok===false?s.err:(s.newest?'最新 '+ago(s.newest):''))}"><span class="dot ${s.ok===false?'off':(stale||!s.n?'wait':'')}"></span><span class="tb ${s.id==='x'?'X':s.tier}">${s.id==='x'?'X':s.tier}</span>${esc(s.name)}<span class="n">${s.ok===false?'失败':s.n+' 条'}</span></div>`}).join('');
  $('#rules').innerHTML=(D.rules||[]).map(r=>`<li>${esc(r)}</li>`).join('');
  $('#updated').textContent='数据更新于 '+tk(D.generated)+' 东京 · '+ago(D.generated);
}

/* 拉数据 */
async function pull(){
  clearTimeout(timer);
  try{
    const r=await fetch(C.FEED+'?t='+Date.now(),{cache:'no-store'});const d=await r.json();
    const changed=d.generated!==lastGen;D=d;lastGen=d.generated;matchers();
    const fresh=new Set();
    D.items.forEach(it=>{if(!SEEN.has(it.id)){SEEN.add(it.id);if(!first){NEW.add(it.id);fresh.add(it.id)}}});
    first=false;LS.set('seen',[...SEEN].slice(-3000));
    renderInfo();
    if(changed){renderFeed(fresh);renderTV(fresh.size>0)}
    const nm=(D.majors||[]).filter(m=>m.ts>LS.get('majSeen',0));
    $('#bellN').hidden=!nm.length;$('#bellN').textContent=nm.length;
    if(fresh.size&&D.items.some(i=>fresh.has(i.id)&&i.major)){const b=$('#bell');b.classList.remove('shake');void b.offsetWidth;b.classList.add('shake');toast('🔔 有新的重大消息')}
    document.title=(NEW.size?`(${NEW.size}) `:'')+'NEWS BREAK · 消息雷达';
  }catch(e){$('#updated').textContent='信号中断，稍后自动重连…'}
  timer=setTimeout(pull,S.iv*1000);
}

/* 遥控器 */
$$('.r-ch button').forEach(b=>b.onclick=()=>{press(b);S.cat=b.dataset.cat;$$('.r-ch button').forEach(x=>x.classList.toggle('on',x===b));S.tvIdx=0;S.shown=60;renderFeed();renderTV(true)});
const TIERS=[['R','推荐'],['C','全部'],['A','仅A']];
$('#tierBtn').onclick=e=>{press(e.currentTarget);const i=(TIERS.findIndex(t=>t[0]===S.tier)+1)%3;S.tier=TIERS[i][0];$('#tierTxt').textContent=TIERS[i][1];renderFeed();renderTV(true);toast('可信度：'+{R:'推荐（A+B+命中自选的C）',C:'全部（含C级线索）',A:'仅 A 级官方一手'}[S.tier])};
$('#hitBtn').onclick=e=>{press(e.currentTarget);S.hit=!S.hit;e.currentTarget.classList.toggle('on',S.hit);renderFeed();renderTV(true)};
$('#majBtn').onclick=e=>{press(e.currentTarget);S.maj=!S.maj;e.currentTarget.classList.toggle('on',S.maj);renderFeed();renderTV(true)};
const step=n=>{S.tvIdx+=n;renderTV(true);tvAuto()};
$('#upBtn').onclick=e=>{press(e.currentTarget);step(-1)};$('#dnBtn').onclick=e=>{press(e.currentTarget);step(1)};
$('#nextBtn').onclick=e=>{press(e.currentTarget);step(1)};
const openTV=()=>{const a=$('#scrTitle');if(a.href)window.open(a.href,'_blank','noopener')};
$('#okBtn').onclick=e=>{press(e.currentTarget);openTV()};$('#openBtn').onclick=e=>{press(e.currentTarget);openTV()};
$('#q').oninput=e=>{S.q=e.target.value;S.shown=60;renderFeed()};
$('#feed').onclick=e=>{
  if(e.target.id==='more'){S.shown+=60;renderFeed();return}
  const o=e.target.closest('[data-orig]');if(o){e.preventDefault();e.stopPropagation();const box=$('#o-'+o.dataset.orig);if(box){box.classList.toggle('open');o.classList.toggle('on',box.classList.contains('open'));}return}
  const c=e.target.closest('[data-c]');if(c){const b=$('#c-'+c.dataset.c);b&&b.classList.toggle('open');return}
  const a=e.target.closest('.card');if(a&&NEW.delete(a.dataset.id)){const n=a.querySelector('.newdot');n&&n.remove();document.title=(NEW.size?`(${NEW.size}) `:'')+'NEWS BREAK · 消息雷达'}
};
$('#bell').onclick=e=>{press(e.currentTarget);LS.set('majSeen',Date.now()/1000);$('#bellN').hidden=true;S.maj=true;$('#majBtn').classList.add('on');renderFeed();renderTV(true);
  document.querySelector('.feed').scrollIntoView({behavior:'smooth'})};

/* 设置抽屉 */
const openSheet=()=>{$('#sheet').hidden=false;$('#sheetBg').hidden=false;pushStatus()};
const closeSheet=()=>{$('#sheet').hidden=true;$('#sheetBg').hidden=true};
$('#gear').onclick=e=>{press(e.currentTarget);openSheet()};$('#closeSheet').onclick=closeSheet;$('#sheetBg').onclick=closeSheet;
function chips(){
  $('#wl').innerHTML=S.wl.map((s,i)=>`<span class="chip">${esc(s)}<button data-k="wl" data-i="${i}">×</button></span>`).join('');
  $('#kw').innerHTML=S.kw.map((s,i)=>`<span class="chip">${esc(s)}<button data-k="kw" data-i="${i}">×</button></span>`).join('');
}
$('#sheet').addEventListener('click',e=>{const b=e.target.closest('.chip button');if(!b)return;S[b.dataset.k].splice(+b.dataset.i,1);LS.set(b.dataset.k,S[b.dataset.k]);chips();matchers();renderFeed();savePrefs()});
function adder(id,k){$(id).addEventListener('keydown',e=>{if(e.key!=='Enter')return;let v=e.target.value.trim();if(!v)return;
  if(k==='wl'){v=v.toUpperCase().replace(/[^A-Z0-9.\-]/g,'');if(!v||S.wl.includes(v)||S.wl.length>=15)return}else if(S.kw.includes(v))return;
  S[k].push(v);LS.set(k,S[k]);e.target.value='';chips();matchers();renderFeed();savePrefs()})}
adder('#wlAdd','wl');adder('#kwAdd','kw');
const sel=(id,k,f)=>{const el=$(id);el.value=S[k];el.onchange=()=>{S[k]=+el.value;LS.set(k,S[k]);f&&f()}};
sel('#iv','iv',pull);sel('#win','win',()=>{renderFeed();renderTV(false)});
$('#motion').checked=S.calm;document.body.classList.toggle('calm',S.calm);
$('#motion').onchange=e=>{S.calm=e.target.checked;LS.set('calm',S.calm);document.body.classList.toggle('calm',S.calm)};
const hrs=[...Array(24).keys()].map(h=>`<option value="${h}">${String(h).padStart(2,'0')}:00</option>`).join('');
$('#quietS').innerHTML=hrs;$('#quietE').innerHTML=hrs;$('#quietS').value=S.quiet.s;$('#quietE').value=S.quiet.e;$('#quietOn').checked=S.quiet.on;
['#quietS','#quietE','#quietOn'].forEach(id=>$(id).onchange=()=>{S.quiet={on:$('#quietOn').checked,s:+$('#quietS').value,e:+$('#quietE').value};LS.set('quiet',S.quiet);savePrefs()});

/* 推送 */
const isIOS=/iP(hone|ad|od)/.test(navigator.userAgent)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
const standalone=matchMedia('(display-mode: standalone)').matches||navigator.standalone;
function token(){let t=LS.get('tok',null);if(!t){const a=new Uint8Array(24);crypto.getRandomValues(a);t=[...a].map(x=>x.toString(16).padStart(2,'0')).join('');LS.set('tok',t)}return t}
async function api(body){const r=await fetch(`${C.SUPABASE_URL}/functions/v1/${C.PUSH_FN}`,{method:'POST',headers:{'content-type':'application/json','apikey':C.SUPABASE_ANON_KEY,'authorization':'Bearer '+C.SUPABASE_ANON_KEY},body:JSON.stringify(body)});
  let j={};try{j=await r.json()}catch(e){}if(!r.ok)throw Object.assign(new Error(j.error||('HTTP '+r.status)),{status:r.status});return j}
const prefs=()=>({wl:S.wl,quiet:S.quiet,tz:'Asia/Tokyo'});
function b64u(s){const p='='.repeat((4-s.length%4)%4),b=atob((s+p).replace(/-/g,'+').replace(/_/g,'/'));return Uint8Array.from([...b].map(c=>c.charCodeAt(0)))}
async function pushStatus(){
  const st=$('#pushState');$('#iosHint').hidden=!(isIOS&&!standalone);
  if(!('serviceWorker' in navigator)||!('PushManager' in window)){st.textContent=isIOS&&!standalone?'这台 iPhone 需要先「添加到主屏幕」才能接收推送。':'这个浏览器不支持网页推送。';$('#pushOn').disabled=true;$('#pushTest').disabled=true;return}
  const reg=await navigator.serviceWorker.ready;const sub=await reg.pushManager.getSubscription();
  st.textContent=sub&&LS.get('pushOK',false)?'✅ 已开启：页面关掉也会收到重大消息推送。':(Notification.permission==='denied'?'通知权限被浏览器拒绝了，需要在系统/浏览器设置里重新允许。':'还没开启。开启后，页面关掉也能收到重大消息。');
  $('#pushOn').textContent=sub&&LS.get('pushOK',false)?'关闭推送':'开启推送';$('#pushTest').disabled=!(sub&&LS.get('pushOK',false));
}
$('#pushOn').onclick=async e=>{press(e.currentTarget);
  try{const reg=await navigator.serviceWorker.ready;let sub=await reg.pushManager.getSubscription();
    if(sub&&LS.get('pushOK',false)){await api({action:'unsubscribe',token:token()}).catch(()=>{});await sub.unsubscribe();LS.set('pushOK',false);toast('已关闭推送');return pushStatus()}
    const perm=await Notification.requestPermission();if(perm!=='granted'){toast('没有拿到通知权限');return pushStatus()}
    sub=sub||await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:b64u(C.VAPID_PUBLIC_KEY)});
    await api({action:'subscribe',token:token(),sub:sub.toJSON(),prefs:prefs()});LS.set('pushOK',true);toast('推送已开启 🔔');
  }catch(err){toast(err.status===404?'推送服务还在开通中，稍后再试':'开启失败：'+err.message,4000)}
  pushStatus()};
$('#pushTest').onclick=async e=>{press(e.currentTarget);try{const r=await api({action:'test',token:token()});toast(r.sent?'测试推送已发出，留意通知栏':'没有找到这台设备的订阅，请重新开启')}catch(err){toast('测试失败：'+err.message,4000)}};
let prefT=null;function savePrefs(){if(!LS.get('pushOK',false))return;clearTimeout(prefT);prefT=setTimeout(()=>api({action:'prefs',token:token(),prefs:prefs()}).catch(()=>{}),800)}

/* 启动 */
chips();matchers();
if('serviceWorker' in navigator)navigator.serviceWorker.register('sw.js').catch(()=>{});
pull();tvAuto();
setInterval(()=>{if(D){$('#updated').textContent='数据更新于 '+tk(D.generated)+' 东京 · '+ago(D.generated)}},30000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)pull()});
