// Drop-in replacement for V14's api/marketplace.mjs: Django owns all lead data.
const fail=(error,status=503)=>new Response(JSON.stringify({error}),{
  status,headers:{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'}});
const methods={health:'GET',request:'POST',customer:'POST',workspace:'GET',update:'POST',events:'GET'};
export function makeBridge({apiUrl, fetcher=fetch}={}){
  return async (req)=>{
    let base;
    try{
      base=new URL(apiUrl);
      if(base.protocol!=='https:'||base.pathname!=='/api/marketplace/'||base.username||base.password||base.search||base.hash)throw Error();
    }catch{return fail('Marketplace backend is not configured.');}
    const incoming=new URL(req.url),action=incoming.searchParams.get('action')||'health';
    if(!Object.hasOwn(methods,action)||methods[action]!==req.method)return fail('Action not supported.',404);
    base.searchParams.set('action',action);
    if(action==='workspace'&&incoming.searchParams.has('view'))base.searchParams.set('view',incoming.searchParams.get('view'));
    const headers={'Accept':'application/json'};
    const origin=req.headers.get('origin');
    if(origin)headers.Origin=origin;
    const bearer=req.headers.get('authorization');
    if(bearer&&/^Bearer [^\s]+$/.test(bearer))headers.Authorization=bearer;
    let body;
    if(req.method==='POST'){
      if(!req.headers.get('content-type')?.startsWith('application/json'))return fail('Expected JSON.',415);
      if(Number(req.headers.get('content-length')||0)>16000)return fail('Request too large.',413);
      body=await req.text();
      if(new TextEncoder().encode(body).length>16000)return fail('Request too large.',413);
      headers['Content-Type']='application/json';
    }
    try{
      const r=await fetcher(base,{method:req.method,headers,body,redirect:'error',cache:'no-store',
        signal:AbortSignal.timeout(12000)});
      if(!r.headers.get('content-type')?.includes('application/json'))return fail('Marketplace backend is not ready.');
      return new Response(await r.text(),{status:r.status,headers:{'Content-Type':'application/json; charset=utf-8',
        'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}});
    }catch{return fail('Marketplace backend is not ready.');}
  };
}
export const config={maxDuration:30};
export default {fetch:makeBridge({apiUrl:process.env.PW_DJANGO_API_URL})};
