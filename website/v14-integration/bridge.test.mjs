import assert from 'node:assert/strict';
import {makeBridge} from './marketplace.mjs';
const url='https://frontend.example/api/marketplace';
const backend='https://backend.example/api/marketplace/';
let request;
const bridge=makeBridge({apiUrl:backend,fetcher:async(u,o)=>{
  request={url:String(u),...o}; return new Response('{"id":"PW-test"}',{status:201,headers:{'Content-Type':'application/json'}});
}});
assert.equal((await makeBridge({})(new Request(url))).status,503);
assert.equal((await bridge(new Request(url+'?action=login',{method:'POST'}))).status,404);
const r=await bridge(new Request(url+'?action=request',{method:'POST',headers:{
  'Content-Type':'application/json','Origin':'https://frontend.example'},body:'{"consent":true}'}));
assert.equal(r.status,201);
assert.equal(request.url,backend+'?action=request');
assert.equal(request.headers.Origin,'https://frontend.example');
assert.equal(request.body,'{"consent":true}');
assert.equal(request.redirect,'error');
assert.equal(r.headers.get('cache-control'),'no-store');
await bridge(new Request(url+'?action=workspace&view=12',{headers:{Authorization:'Bearer fake-token',Cookie:'secret=not-forwarded'}}));
assert.equal(request.headers.Authorization,'Bearer fake-token');
assert.equal(request.headers.Cookie,undefined);
assert.equal(request.url,backend+'?action=workspace&view=12');
assert.equal((await bridge(new Request(url+'?action=request',{method:'POST',headers:{'Content-Type':'text/plain'},body:'x'}))).status,415);
assert.equal((await bridge(new Request(url+'?action=request',{method:'POST',headers:{'Content-Type':'application/json'},body:'x'.repeat(16001)}))).status,413);
const html=makeBridge({apiUrl:backend,fetcher:async()=>new Response('<html>Sign in</html>',{headers:{'Content-Type':'text/html'}})});
assert.equal((await html(new Request(url))).status,503);
console.log('PASS: bridge forwards whitelisted JSON, origin, bearer and provider filter; rejects pilot login, cookies, oversize and HTML.');
