// news-push：消息雷达 重大消息推送。
//  浏览器(匿名, 设备随机令牌): subscribe / prefs / unsubscribe / test / ping
//  GitHub Actions(带 x-cron-secret): broadcast {majors:[...]}
import webpush from 'npm:web-push@3.6.7';
import { createClient } from 'npm:@supabase/supabase-js@2';
const cors={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'authorization, x-client-info, apikey, content-type','Access-Control-Allow-Methods':'POST, OPTIONS'};
webpush.setVapidDetails(Deno.env.get('VAPID_SUBJECT')||'mailto:admin@example.com',Deno.env.get('VAPID_PUBLIC_KEY')!,Deno.env.get('VAPID_PRIVATE_KEY')!);
const admin=createClient(Deno.env.get('SUPABASE_URL')!,Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!);
const J=(o:unknown,s=200)=>new Response(JSON.stringify(o),{status:s,headers:{...cors,'content-type':'application/json'}});
async function H(t:string){const d=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(t));return [...new Uint8Array(d)].map(b=>b.toString(16).padStart(2,'0')).join('')}
function cleanPrefs(p:any){const q=p?.quiet||{};return{wl:(Array.isArray(p?.wl)?p.wl:[]).slice(0,15).map((s:any)=>String(s).toUpperCase().replace(/[^A-Z0-9.\-]/g,'').slice(0,12)),
  quiet:{on:!!q.on,s:Math.min(23,Math.max(0,+q.s||0)),e:Math.min(23,Math.max(0,+q.e||0))},tz:'Asia/Tokyo'}}
function quietNow(p:any){const q=p?.quiet;if(!q?.on||q.s===q.e)return false;
  const h=+new Intl.DateTimeFormat('en-US',{timeZone:p.tz||'Asia/Tokyo',hour:'numeric',hourCycle:'h23'}).format(new Date());
  return q.s<q.e?(h>=q.s&&h<q.e):(h>=q.s||h<q.e)}
async function send(s:any,payload:any){try{const r=await webpush.sendNotification({endpoint:s.endpoint,keys:{p256dh:s.p256dh,auth:s.auth}},JSON.stringify(payload),{TTL:3*3600,urgency:'high'});return r.statusCode}
  catch(e:any){if(e.statusCode===404||e.statusCode===410)await admin.from('news_push_subs').delete().eq('id',s.id);return e.statusCode||0}}
Deno.serve(async(req)=>{
  if(req.method==='OPTIONS')return new Response('ok',{headers:cors});
  try{
    const b=await req.json().catch(()=>({}));const a=b.action;
    if(a==='ping')return J({ok:true});
    if(a==='broadcast'){
      if(req.headers.get('x-cron-secret')!==Deno.env.get('NEWS_CRON_SECRET'))return J({error:'forbidden'},403);
      const majors=(Array.isArray(b.majors)?b.majors:[]).slice(0,10);if(!majors.length)return J({sent:0});
      const {data:subs}=await admin.from('news_push_subs').select('*');const out:any[]=[];
      for(const s of subs||[]){
        if(quietNow(s.prefs)){out.push({s:s.id.slice(0,6),skip:'quiet'});continue}
        const since=new Date(Date.now()-3600e3).toISOString();
        const {count}=await admin.from('news_push_sent').select('*',{count:'exact',head:true}).eq('sub_id',s.id).gte('sent_at',since);
        let budget=6-(count||0);
        for(const m of majors){if(budget<=0)break;
          const k=String(m.id||'').slice(0,200);if(!k)continue;
          const {error}=await admin.from('news_push_sent').insert({sub_id:s.id,k});if(error)continue;   // 已推过
          const title=`🔔 ${String(m.reason||'重大消息').slice(0,60)}`;
          const body=`${m.pub?'['+String(m.pub).slice(0,40)+'] ':''}${String(m.title||'').slice(0,180)}`;
          const st=await send(s,{title,body,tag:'nr-'+k.slice(0,60),url:m.link||'./'});out.push({s:s.id.slice(0,6),st});budget--}
      }
      await admin.from('news_push_sent').delete().lt('sent_at',new Date(Date.now()-8*864e5).toISOString());
      return J({subs:(subs||[]).length,results:out});
    }
    const tok=String(b.token||'');if(tok.length<32||tok.length>128)return J({error:'bad token'},400);
    const th=await H(tok);
    if(a==='subscribe'){const s=b.sub||{};const k=s.keys||{};
      if(!/^https:\/\//.test(s.endpoint||'')||!k.p256dh||!k.auth)return J({error:'bad subscription'},400);
      const {count}=await admin.from('news_push_subs').select('*',{count:'exact',head:true});if((count||0)>300)return J({error:'full'},429);
      await admin.from('news_push_subs').delete().eq('endpoint',s.endpoint).neq('token_hash',th);
      const {error}=await admin.from('news_push_subs').upsert({token_hash:th,endpoint:s.endpoint,p256dh:k.p256dh,auth:k.auth,prefs:cleanPrefs(b.prefs),updated_at:new Date().toISOString()},{onConflict:'token_hash'});
      if(error)return J({error:error.message},500);return J({ok:true})}
    if(a==='prefs'){await admin.from('news_push_subs').update({prefs:cleanPrefs(b.prefs),updated_at:new Date().toISOString()}).eq('token_hash',th);return J({ok:true})}
    if(a==='unsubscribe'){await admin.from('news_push_subs').delete().eq('token_hash',th);return J({ok:true})}
    if(a==='test'){const {data:s}=await admin.from('news_push_subs').select('*').eq('token_hash',th).maybeSingle();if(!s)return J({sent:0});
      const st=await send(s,{title:'🔔 消息雷达 · 测试推送',body:'推送通道正常。有重大消息时，就算页面关着也会这样提醒你。',tag:'nr-test',url:'./'});return J({sent:st>=200&&st<300?1:0,status:st})}
    return J({error:'unknown action'},400);
  }catch(e){return J({error:String(e)},500)}});
