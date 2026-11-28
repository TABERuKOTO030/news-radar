const V='nr-v4';
const ASSETS=['./','index.html','styles.css','config.js','app.js','manifest.json','fonts/fredoka.woff2','fonts/quick.woff2','icons/icon-192.png','icons/badge.png'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(V).then(c=>c.addAll(ASSETS)).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==V).map(k=>caches.delete(k)))).then(()=>self.clients.claim()))});
self.addEventListener('fetch',e=>{const u=new URL(e.request.url);if(e.request.method!=='GET'||u.origin!==location.origin)return;
  if(u.pathname.endsWith('/data/feed.json')){e.respondWith(fetch(e.request).catch(()=>caches.match(e.request,{ignoreSearch:true})));return}
  e.respondWith(fetch(e.request).then(r=>{const c=r.clone();caches.open(V).then(x=>x.put(e.request,c));return r}).catch(()=>caches.match(e.request,{ignoreSearch:true})))});
self.addEventListener('push',e=>{let d={};try{d=e.data.json()}catch(_){d={title:'消息雷达',body:'有一条重大消息'}}
  e.waitUntil(self.registration.showNotification(d.title||'消息雷达 · 重大消息',{body:d.body||'',tag:d.tag||'nr',renotify:true,icon:'icons/icon-192.png',badge:'icons/badge.png',data:{url:d.url||'./'}}))});
self.addEventListener('notificationclick',e=>{e.notification.close();const url=e.notification.data&&e.notification.data.url||'./';
  e.waitUntil(clients.matchAll({type:'window',includeUncontrolled:true}).then(cs=>{if(url.startsWith('http'))return clients.openWindow(url);for(const c of cs){if('focus'in c)return c.focus()}return clients.openWindow('./')}))});
