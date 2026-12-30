// Disposable isolated Docker Manager only. Runtime-independent MCP and recovery probe.
import {readFileSync as read,writeFileSync as write,existsSync as exists,statSync, realpathSync} from 'node:fs'
import {spawnSync} from 'node:child_process'
import {randomUUID as uuid,createHash} from 'node:crypto'
process.umask(0o077)
const start=Date.now(),op=process.env.GB_LAB_PHASE,tag=process.env.GB_LAB_ID
let stage="initialize"
const r={redacted:true,fixture:"@SESSION@",op,tag,time:new Date().toISOString()}
const dir=exists("/data/aio/data/postgres/PG_VERSION")?"/data/aio":""
const home=dir?dir+"/gbrain-home":"/var/lib/gbrain"
const dot=home+"/.gbrain",cert=(dir?dir+"/caddy":"/config/caddy")+"/certs",cred="/tmp/gbdm-client"
const docs=process.env.GB_LAB_SOURCE==="my-brain"?"/my-brain":"/source/brain"
const sha=b=>createHash('sha256').update(b).digest('hex')
const check=(ok,desc)=>{if(!ok){r.check=desc;throw Error()}}
const run=(cmd,input="",timeout=150000)=>{
  const proc=spawnSync(cmd[0],cmd.slice(1),{input,timeout,encoding:"utf8",maxBuffer:8*1024*1024})
  if(proc.status!==0){
    r.failed_command=cmd[0]==="gosu"?cmd.slice(1,4):cmd.slice(0,1)
    r.exit=proc.status
    r.categories=[...new Set((proc.stderr+" "+proc.stdout).toLowerCase().match(/permission denied|invalid scope|duplicate|writer_|registration|unrecognized|missing|invalid|conflict|not found|error|unreachable|refused|timeout|unknown|empty|authentication|usage|syntax|already exists|no such file|insufficient|key required|expected|unsupported|ambiguous|no provider|disabled|failed|does not exist|native|unsafe|federate|database|runtime|context|mismatch|revision|request.id|could not|unavailable/g))]
    throw Error()
  }
  return proc.stdout.trim()
}
const cli=(...args)=>run(["gosu","gbrain","env","HOME="+home,"gbrain",...args])
const psql=s=>run(["gosu","postgres","psql","-XAtq","-v","ON_ERROR_STOP=1","-d",process.env.POSTGRES_DB||"gbrain"],s)
const origin="https://127.0.0.1:3132"
function request(path,payload,token,form=false){
  const raw=payload===undefined?null:(form?new URLSearchParams(payload).toString():JSON.stringify(payload))
  let headers=["Accept: application/json, text/event-stream", "Content-Type: "+(form?"application/x-www-form-urlencoded":"application/json")]
  if(token)headers.push("Authorization: Bearer "+token)
  let config=headers.map(h=>"header = "+JSON.stringify(h)).join("\n")+"\n"
  if(raw)config+="data-binary = "+JSON.stringify(raw)+"\n"
  let out=run(["curl","-q","--noproxy","*","-sS","--max-time","60","--cacert",cert+"/ca.pem","-K","-","-w","\n%{http_code}",origin+path],config)
  let code=+out.slice(-3)
  return [code,out.slice(0,-3).trim()]
}
const init={jsonrpc:"2.0",id:1,method:"initialize",params:{protocolVersion:"2025-06-18",capabilities:{},clientInfo:{name:"legacy-lab",version:"1"}}}
const page="saltmarsh-fieldwork",marker="cormorant943"
const body=(word)=>"---\ntitle: Marsh nesting survey\ntype: note\n---\n\n# Marsh nesting survey\n\nScarlet ibis breed among mangroves in estuarine wetlands. Nesting observations by boat documented chicks and feathers. "+marker+" "+word+".\n"
const source=process.env.GB_LAB_SOURCE||"default"
function register(name,scope){
 const res=cli("auth","register-client","fixture-"+name,"--source",source,"--scopes",scope,"--token-endpoint-auth-method","client_secret_post")
 const id=/Client ID:\s+(\S+)/.exec(res)?.[1],key=/Client Secret:\s+(\S+)/.exec(res)?.[1]
 check(id&&key,"issued")
 return [id,key,scope]
}
function connect([client_id,client_secret,scope]){
 const [status,resp]=request("/token",{grant_type:"client_credentials",client_id,client_secret,scope},null,true)
 r.token_status=status
 check(status===200,"access token")
 const token=JSON.parse(resp).access_token
 check(token&&request("/mcp",init,token)[0]===200,"initialize")
 check([200,202,204].includes(request("/mcp",{jsonrpc:"2.0",method:"notifications/initialized"},token)[0]),"ack")
 let id=10
 return (name,args)=>{
  let [status,reply]=request("/mcp",{jsonrpc:"2.0",id:++id,method:"tools/call",params:{name,arguments:args}},token)
  r.http=status
  if([401,403].includes(status))return {isError:true}
  check(status===200,"call")
  let items=reply.split("\n").filter(l=>l.startsWith('data:')).map(l=>l.slice(5).trim())
  let data=(items.length?items:[reply]).map(l=>JSON.parse(l)).find(x=>x.id===id)
  check(data,"result")
  return data.error?{isError:true,code:data.error.code}:data.result
 }
}
function put(call,word,revision){
 const res=call("put_page",{slug:page,source_id:source,request_id:uuid(),content:body(word),content_origin:"tool_output",...(revision?{expected_revision:revision}:{})})
 if(res.isError)r.write_codes=[res.code,...(JSON.stringify(res).toLowerCase().match(/permission|writer|denied|invalid|unknown|source|conflict|revision|authorization|content|scope|forbidden|missing|input|unsafe|claim/g)||[])]
 check(!res.isError,"write")
}
function get(call,word){
 const res=call("get_page",{source_id:source,slug:page,include_content:true})
 check(!res.isError,"get")
 const doc=JSON.parse(res.content[0].text)
 check(doc.content.includes(word)&&doc.content.includes(marker),"known content")
 return doc.revision
}
function seed(){
 stage="register"
 check(!exists(cred),"new credentials")
 const pairs=[register("writer","read write"),register("reviewer","read"),register("reader","read")]
 const current="dune001"
 write(cred,JSON.stringify({pairs,current,source}),{flag:"wx",mode:0o600})
 stage="initial client"
 const call=connect(pairs[0])
 stage="first known MCP page"
 put(call,current)
 r.has_revision=!!get(call,current)
}
function auth(modify=false){
 stage="TLS and MCP"
 check(request("/health")[0]===200,"health")
 r.unauth=request("/mcp",init)[0]
 check([401,403].includes(r.unauth),"no credentials")
 const save=JSON.parse(read(cred))
 stage="existing credential"
 const call=connect(save.pairs[0])
 check(save.source===source,'same source')
 const prev=get(call,save.current)
 r.has_revision=!!prev
 check(prev,"revision")
 const reader=connect(save.pairs[2])
 check(get(reader,save.current)===prev,"reader")
 const reject=reader("put_page",{slug:page,source_id:source,request_id:uuid(),content:body("denied"),content_origin:"tool_output",expected_revision:prev})
 check(reject.isError && get(call,save.current)===prev,"reader denied")
 r.readonly_denied=true
 if(modify){
   stage="known revision update"
   let word=process.env.GB_LAB_WORD||"mangrove002"
   check(word!==save.current,"new word")
   put(call,word,prev)
   let next=get(call,word)
   if(prev)check(prev!==next,"changed revision")
   const stale=call("put_page",{slug:page,source_id:source,request_id:uuid(),content:body("stale"),content_origin:"tool_output",expected_revision:prev})
   check(stale.isError && get(call,word)===next,"stale revision")
   r.stale_denied=true
   save.current=word
   write(cred,JSON.stringify(save))
   r.modified=true
 }
 stage="disk verification"
 const route=psql("select local_path from sources where id='"+source+"'")
 const file=route+"/"+page+".md"
 r.native_file=exists(file)
 if(r.native_file){
    const disk=read(file)
    check(disk.includes(save.current),"disk")
    r.document_sha=sha(disk)
 }
 check(r.native_file,"native page")
 r.source_route=route===docs?"external":(route.startsWith(home+"/")?"internal":"other")
}

try{
 check(exists("/.dockerenv")&&/^[a-z0-9_-]+$/.test(tag)&&/^[a-z0-9_-]+$/.test(source),"scope")
 check(read('/sys/fs/cgroup/memory.max','utf8').trim()==='4294967296' && !exists('/var/run/docker.sock') && run(['hostname'])==='@SESSION@-x'+tag,'limits')
 check(psql("select value from config where key='version'")===process.env.EXPECTED_SCHEMA,'schema')
 check(psql("select local_path from sources where id='"+source+"'")===docs,'mount')
 for(const action of op.split(",")){
  if(action==="seed")seed()
  else if(action==="edit")auth(true)
  else if(action==="auth")auth()
  else throw Error()
 }
 r.result="pass"
}catch(e){
 r.kind=e.name
 r.stage=stage
 r.result="failed"
}
r.seconds=(Date.now()-start)/1000
console.log(JSON.stringify(r))
process.exitCode=r.result==="pass"?0:1
