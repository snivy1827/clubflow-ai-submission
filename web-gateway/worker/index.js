// Stable HTTPS entry point for the existing Python Calendar consent service.
// Provider tokens stay in the Python process; no OAuth state is stored here.
const routes = new Map([
  ['/connect','GET'], ['/begin','POST'], ['/oauth/google/callback','GET'],
  ['/calendars','GET'], ['/events','POST'], ['/select','POST'],
]);
const headers = {
  'Content-Type':'text/html; charset=utf-8', 'Cache-Control':'no-store',
  // Preserve Origin on native form POSTs without including ticket/code paths in Referer.
  'Referrer-Policy':'strict-origin', 'X-Content-Type-Options':'nosniff',
  'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https://accounts.google.com; frame-ancestors 'none'; base-uri 'none'",
};
const escape = value => String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function page(body, status=200) {
  return new Response(`<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ClubFlow 日曆試玩</title><style>body{font:18px/1.8 system-ui,sans-serif;max-width:760px;margin:64px auto;padding:0 24px;color:#20333b;background:#f7faf8}h1{line-height:1.3}a{color:#17634d}.tag{color:#49725e;font-weight:600}main{padding:32px;background:white;border:1px solid #dce7df;border-radius:16px}small{color:#52635c}</style></head><body><main><p class="tag">ClubFlow AI</p>${body}</main></body></html>`,{status,headers});
}
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method==='GET' && url.pathname==='/') return page(
      '<h1>用自己的日曆，試玩社課簽到</h1><p>先加入作品提供者的 Discord 試玩伺服器，在 <code>#clubflow-chat</code> 使用 <code>/try connect_calendar</code> 取得私人授權連結。</p><ol><li>登入自己的 Google，授權唯讀日曆。</li><li>選擇日曆與可公開的測試活動。</li><li>確認後回 Discord 建立只指定本人的試玩簽到。</li></ol><p>你不需要建立 bot、Google Cloud 專案或提供 API key。</p><p><a href="/privacy">資料使用與隱私說明</a></p><small>目前為獨立測試環境；實際可用性以 Discord bot 的連線狀態為準。</small>');
    if (request.method==='GET' && url.pathname==='/privacy') return page(
      '<h1>資料使用與隱私說明</h1><p>ClubFlow AI 試玩只要求 Google 日曆清單與活動的唯讀權限，不修改你的 Google 日曆。</p><p>Google access token 與尚未發佈的活動選擇暫存在測試 bot 的記憶體，有效期最長一小時，重啟即清除，不保存 refresh token。每個 Discord 使用者的連線分開保存。</p><p>只有你確認的活動標題、日期、時間及地點會用於建立 Discord 簽到，並保存在試玩 bot 的資料庫與共用試玩頻道中；其他成員可能看到它們，請使用可公開的測試活動。</p><p>你可使用 <code>/try disconnect_calendar</code> 清除本次連線，或到 <a href="https://myaccount.google.com/connections">Google 第三方連線</a> 撤回應用授權。清除連線不會自動刪除已張貼的 Discord 簽到；可聯絡作品提供者處理試玩資料。</p>'+
      (env.SUPPORT_EMAIL ? `<p>支援與資料處理聯絡：<a href="mailto:${escape(env.SUPPORT_EMAIL)}">${escape(env.SUPPORT_EMAIL)}</a></p>` : '<p>支援與資料處理：請透過試玩 Discord 伺服器聯絡作品提供者。</p>')+
      '<p><a href="/">回到試玩說明</a></p>');
    if (!routes.has(url.pathname)) return page('<h1>找不到頁面</h1><p>請從 Discord 取得新的私人授權連結。</p>',404);
    if (request.method!==routes.get(url.pathname)) return new Response('Method not allowed',{status:405,headers:{...headers,'Allow':routes.get(url.pathname)}});
    if (request.method==='POST' && request.headers.get('Origin')!==url.origin) return page('<h1>請重新開啟授權連結</h1>',403);
    let upstream;
    try { upstream=new URL(env.UPSTREAM_BASE); } catch { return page('<h1>日曆連線尚未開放</h1><p>請稍後再從 Discord 嘗試；目前不會收取或保存 Google 授權。</p>',503); }
    if (upstream.protocol!=='https:' || upstream.pathname!=='/' || upstream.search || upstream.hash || upstream.username || upstream.password || !env.UPSTREAM_GATEWAY_SECRET || env.UPSTREAM_GATEWAY_SECRET.length<32)
      return page('<h1>日曆連線尚未開放</h1>',503);
    const forwardHeaders=new Headers();
    for (const key of ['Accept','Content-Type','Origin']) {
      const value=request.headers.get(key);if(value)forwardHeaders.set(key,value);
    }
    // Never forward the hosting platform's sign-in cookies to the bot.
    const cookie=request.headers.get('Cookie')?.match(/(?:^|;\s*)(__Host-clubflow=[^;]*)/);
    if(cookie)forwardHeaders.set('Cookie',cookie[1]);
    forwardHeaders.set('X-ClubFlow-Proxy-Token',env.UPSTREAM_GATEWAY_SECRET);
    forwardHeaders.set('X-ClubFlow-Original-Host',url.host);
    const body=request.method==='POST'?await request.arrayBuffer():undefined;
    if(body && body.byteLength>8192)return page('<h1>資料過長</h1>',413);
    let response;
    try {
      response=await fetch(new URL(url.pathname+url.search,upstream),{
        method:request.method,headers:forwardHeaders,body,redirect:'manual',signal:AbortSignal.timeout(30000),
      });
    } catch { return page('<h1>測試 bot 暫時未連線</h1><p>請稍後重新從 Discord 操作。</p>',503); }
    const outputHeaders=new Headers(headers);
    for(const key of ['Content-Type','Content-Security-Policy','Location']) {
      const value=response.headers.get(key);if(value)outputHeaders.set(key,value);
    }
    const sessionCookie=response.headers.get('Set-Cookie');
    if(sessionCookie?.startsWith('__Host-clubflow='))outputHeaders.set('Set-Cookie',sessionCookie);
    const location=outputHeaders.get('Location');
    if(location) {
      const dest=new URL(location,url.origin);
      if(dest.origin!==url.origin && !(dest.origin==='https://accounts.google.com' && dest.pathname.startsWith('/o/oauth2/')))
        return page('<h1>授權重新導向未通過檢查</h1>',502);
    }
    return new Response(response.body,{status:response.status,headers:outputHeaders});
  },
};
