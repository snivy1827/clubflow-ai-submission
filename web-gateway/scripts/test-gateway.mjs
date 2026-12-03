import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
const source=await readFile(new URL('../worker/index.js',import.meta.url),'utf8');
const {default:worker}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
const origin='https://trial.example';
const env={UPSTREAM_BASE:'https://synthetic.trycloudflare.com',UPSTREAM_GATEWAY_SECRET:'synthetic-gateway-key-for-tests-only'};
const originalFetch=globalThis.fetch;
let called=0;
globalThis.fetch=async(input,options)=>{
  called++;
  assert.equal(new URL(input).origin,env.UPSTREAM_BASE);
  assert.equal(options.headers.get('X-ClubFlow-Original-Host'),'trial.example');
  assert.equal(options.headers.get('X-ClubFlow-Proxy-Token'),env.UPSTREAM_GATEWAY_SECRET);
  assert.equal(options.headers.get('Authorization'),null);
  assert.equal(options.headers.get('Cookie'),'__Host-clubflow=synthetic-browser-session');
  assert.equal(options.redirect,'manual');
  return new Response('synthetic upstream',{headers:{'X-Private':'never forward'}});
};
try {
  let r=await worker.fetch(new Request(origin+'/'),{});
  assert.equal(r.status,200);assert.match(await r.text(),/不需要建立 bot/);
  assert.equal(r.headers.get('Referrer-Policy'),'strict-origin');
  assert.match(r.headers.get('Content-Security-Policy'),/form-action 'self' https:\/\/accounts\.google\.com;/);
  r=await worker.fetch(new Request(origin+'/privacy'),{SUPPORT_EMAIL:'<script>'});
  assert.match(await r.text(),/&lt;script&gt;/);
  r=await worker.fetch(new Request(origin+'/connect?t=synthetic'),{});assert.equal(r.status,503);
  r=await worker.fetch(new Request(origin+'/arbitrary'),env);assert.equal(r.status,404);
  assert.equal(called,0);
  r=await worker.fetch(new Request(origin+'/begin',{method:'POST',headers:{Origin:'https://attacker.example'}}),env);
  assert.equal(r.status,403);assert.equal(called,0);
  r=await worker.fetch(new Request(origin+'/begin',{method:'POST',headers:{Origin:'null'}}),env);
  assert.equal(r.status,403);assert.equal(called,0);
  r=await worker.fetch(new Request(origin+'/connect?t=synthetic',{headers:{Authorization:'must-not-forward',
    Cookie:'hosting_session=must-not-forward; __Host-clubflow=synthetic-browser-session; other_session=must-not-forward'}}),env);
  assert.equal(r.status,200);assert.equal(r.headers.get('X-Private'),null);assert.equal(called,1);
  assert.equal(r.headers.get('Referrer-Policy'),'strict-origin');
  r=await worker.fetch(new Request(origin+'/select',{method:'POST',body:'x'.repeat(8193),headers:{Origin:origin}}),env);
  assert.equal(r.status,413);assert.equal(called,1);
  globalThis.fetch=async()=>new Response('',{status:303,headers:{Location:'https://attacker.example'}});
  r=await worker.fetch(new Request(origin+'/connect'),env);assert.equal(r.status,502);
  globalThis.fetch=async()=>new Response('',{status:303,headers:{Location:'https://accounts.google.com/o/oauth2/auth?synthetic'}});
  r=await worker.fetch(new Request(origin+'/begin',{method:'POST',headers:{Origin:origin}}),env);
  assert.equal(r.status,303);assert.equal(r.headers.get('Cache-Control'),'no-store');
  console.log(JSON.stringify({gateway_checks:9,passed:true,external_network_calls:0}));
} finally {globalThis.fetch=originalFetch;}
