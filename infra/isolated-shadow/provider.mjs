// Private, synthetic inputs only. One short-lived container with an isolated network namespace.
import {configureGateway, embed, embedQuery, getEmbeddingDimensions, getEmbeddingModel} from '/opt/gbrain/src/core/ai/gateway.ts';
const timer=setTimeout(()=>{console.error('HOLD provider timeout');process.exit(74)},70000);
const tag='embeddinggemma-2:740m', origin='http://127.0.0.1:11434';
const hash='f4981a15b99858ad1f2e0729416e526be7b4f428291b40082b9e4f7b27b5f62f';
const input='A gardener planted carrots in a raised bed.', query='growing vegetables', prefix='task: search result | query: ';
let phase='init',relay,calls=0,tally=0,invalid=0,realWidth=0;
function check(ok){if(!ok)throw Error('test condition')}
async function resident(){
  const r=await fetch(origin+'/api/ps',{redirect:'error',signal:AbortSignal.timeout(4000)});
  check(r.ok);
  const models=(await r.json()).models, m=models[0];
  check(models.length===1 && m.name===tag && m.digest===hash && m.size>0 && m.size_vram===0);
}
function setup(route,n){
  configureGateway({base_urls:{ollama:route},env:{},embedding_model:'ollama:'+tag,embedding_dimensions:n,chat_fallback_chain:[]});
  check(getEmbeddingDimensions()===n && getEmbeddingModel()==='ollama:'+tag);
}
function vec(v,n){check(v.length===n && v.every(Number.isFinite) && v.some(x=>x!==0))}
const run=()=>embed([input],{maxRetries:0,abortSignal:AbortSignal.timeout(8000)});
async function serve(req){
  try{
    check(req.method==='POST' && new URL(req.url).pathname==='/v1/embeddings');
    const body=await req.json(),values=[body.input].flat();
    check(body.model===tag && values.length===1 && values[0]===(phase==='prefix'?prefix+query:input));
    calls++;
    if(phase==='loss')return Response.json({error:{message:'local temporary outage',type:'server_error'}},{status:503});
    if(phase==='delay')await Bun.sleep(1000);
    // Do not forward headers, credentials or arbitrary body parameters.
    const response=await fetch(origin+'/v1/embeddings',{method:'POST',redirect:'error',signal:AbortSignal.timeout(6000),
      headers:{'Content-Type':'application/json'},body:JSON.stringify({model:tag,input:values,...(phase==='alternate'?{dimensions:512}:{})})});
    check(response.ok);
    const data=await response.json();
    check(data.data.length===1);
    realWidth=data.data[0].embedding.length;
    vec(data.data[0].embedding,phase==='alternate'?512:768);
    tally++;
    return Response.json(data);
  }catch{invalid++;return new Response('invalid trial',{status:400})}
}
async function deny(dimensions){
  let seen=false;
  try{await run()}catch(e){
    seen=dimensions?/dim mismatch.*returned 768.*expects 1024/i.test(e.message):true;
  }
  check(seen && invalid===0);
}
const wrapper=String.raw`
import sys,hashlib
root='/usr/local/lib'
assert hashlib.sha256(open(root+'/gbrain_schema.py','rb').read()).hexdigest()=='73a296fcc594c87b9005d9efb9fa4fcbbd285c876e4d3ca07057df87981a512a'
sys.path.insert(0,root)
import gbrain_schema as schema, gbrain_settings as settings
model='ollama:embeddinggemma-2:740m'
c=dict(embedding_model=model,embedding_dimensions=768)
s=dict(in_progress=False,conflict=False,has_vectors=True,physical=768,dims='768',model=model)
schema.check_embedding(c,s,{})
def rejects(fn,*args):
 try:fn(*args)
 except settings.SetupError:return
 raise AssertionError
rejects(schema.check_embedding,dict(c,embedding_model='ollama:synthetic'),s,{})
rejects(schema.check_embedding,c,s,dict(GBRAIN_EMBEDDING_MODEL='ollama:synthetic'))
rejects(schema.check_embedding,c,s,dict(GBRAIN_EMBEDDING_DIMENSIONS='1024'))
rejects(settings.fresh_options,dict(EMBEDDING_MODEL='ollama:embeddinggemma',EMBEDDING_DIMENSIONS='512'))
rejects(settings.check_together_redirect,dict(TOGETHER_API_KEY='synthetic'))
assert not settings.first_install_file(dict(chat_model='local',expansion_model='local'),{})
assert '--no-embedding' in settings.fresh_options(dict(EMBEDDING_MODEL='none'))[0]
assert settings.fresh_options({})[1]['embedding_query_prefix']=='task: search result | query: '
args,flags=settings.fresh_options(dict(EMBEDDING_MODEL=model,EMBEDDING_DIMENSIONS='512',OLLAMA_BASE_URL='http://127.0.0.1:11434'))
assert '512' in args and 'embedding_query_prefix' not in flags
`;
try{
  phase='wrapper';
  const py=Bun.spawnSync(['python3','-IB','-c',wrapper],{stdout:'pipe',stderr:'pipe'});
  check(py.exitCode===0);
  console.log('provider packaged preflight pass synthetic snapshots equal-width swap, dimension, credential, chat opt-in, keyword-only');
  phase='immediate';
  await resident();setup(origin+'/v1',768);vec((await run())[0],768);
  console.log('provider direct live 768');
  relay=Bun.serve({hostname:'127.0.0.1',port:0,fetch:serve});
  const endpoint='http://127.0.0.1:'+relay.port+'/v1';
  setup(endpoint,768);
  phase='delay';const start=Date.now();vec((await run())[0],768);
  check(tally===1 && Date.now()-start>=985);
  console.log('provider delayed relay live 768 ms',Date.now()-start);
  phase='loss';await deny(false);check(calls===2 && tally===1);
  phase='recover';vec((await run())[0],768);check(tally===2);
  phase='prefix';vec(await embedQuery(query,{queryPrefix:prefix,abortSignal:AbortSignal.timeout(8000)}),768);check(tally===3);
  console.log('provider injected 503 refused, same endpoint recovery live, explicit query prefix observed');
  phase='mismatch';setup(endpoint,1024);await deny(true);check(tally===4 && realWidth===768);
  console.log('provider live 768 rejected for expected 1024');
  phase='alternate';setup(endpoint,512);vec((await run())[0],512);check(tally===5 && realWidth===512);
  console.log('provider custom relay explicit width 512 live');
  phase='final';setup(origin+'/v1',768);vec((await run())[0],768);await resident();
  check(!invalid && calls===6);
  console.log('provider direct restored 768 resident');
  console.log('PASS-provider');
}catch{
  console.error('HOLD provider',phase,'calls',calls,'forwarded',tally,'invalid',invalid,'width',realWidth); process.exitCode=73;
}finally{if(relay)relay.stop(true);clearTimeout(timer)}
