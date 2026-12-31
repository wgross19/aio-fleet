// Synthetic profile only. Run under isolated DinD guard. No model or external network.
import {createHash, randomUUID} from "node:crypto";
import {existsSync, lstatSync, readFileSync, realpathSync} from "node:fs";
import {spawnSync} from "node:child_process";
import {join} from "node:path";

const lab = process.env.GB_FIELD;
const source = "default", slug = "notes/aio-segment-xxmjeihj";
const aliases = ["Tidal station XXmjeihJ", "Aster inlet XXmjeihJ"];
const observations = [
  "Original tide gauge was installed.",
  "Reviewed tide gauge was calibrated.",
  "Independent survey confirmed the new reading.",
];
const marker = ["indigo", "saffron", "cerulean"];
const byteCount = s => Buffer.byteLength(s, "utf8");
const hash = b => createHash("sha256").update(b).digest("hex");
const fingerprint = b => hash(JSON.stringify(b));
const phase = process.env.GBRAIN_SEGMENT_MODE;
const revisionExpected = process.env.GBRAIN_SEGMENT_EXPECT || "";
const version = "@PATCH@";
const home = existsSync("/data/aio/data/postgres/PG_VERSION") ? "/data/aio/gbrain-home" : "/var/lib/gbrain";
const start = Date.now();
const report = {fixture: lab, redacted: true, time: new Date().toISOString(), commands: 0};
let stage = "initial", file, fixtureDir;
const must = (condition, label) => {
  if (!condition) {
    report.check = label;
    throw Error(label);
  }
};
const block = n => "Gauge ribbon was " + marker[n] + " during inspection.";
const event = n => "- **2026-11-" + (11+n) + "** | Field station — " + observations[n];

export function payload(n) {
  const body = ["# Aster tidal station", "Original readings follow. Shore marker XXmjeihJ."];
  for (let part = 0; part < 128; part++) {
    body.push("## Measured transect " + String(part).padStart(3, "0"));
    if (part === 61) body.push(block(n));
    let group = [];
    for (let line = 0; line < 64; line++) {
      const serial = String(64 * part + line).padStart(5, "0");
      group.push("Tidal record " + serial + " at Île Aster. Water level " + (1000 + (line * 73 + part * 19) % 500) + " mm. Wind from grid " + (100 + (part * 29 + line * 3) % 249) + "°. Reed beds stable and a grey heron passed the downstream watch point.");
      if (group.length === 8) { body.push(group.join("\n")); group = []; }
    }
  }
  body.push("Last transect verified. Outer marker XXmjeihJ.");
  const truth = body.join("\n\n");
  const timeline = "## Timeline\n\n" + observations.slice(0,n+1).map((_,i) => event(i)).join("\n");
  const head = ["---","type: note","title: Aster tidal station","facts_backstop: false","aliases:",...aliases.map(a => "  - " + a),"---"].join("\n");
  const full = head + "\n\n" + truth + "\n\n<!-- timeline -->\n\n" + timeline + "\n";
  must(byteCount(truth) > 1048576 && byteCount(full) < 1250000, "synthetic size bound");
  return {truth,timeline,full};
}

export function edits(n) {
  return [
    {old_text: block(n), new_text: block(n+1)},
    {old_text: event(n), new_text: event(n)+"\n"+event(n+1)},
  ];
}

function run(cmd, data="", stale=false) {
  const remaining = 210000 - (Date.now()-start);
  must(remaining > 0 && ++report.commands <= 64, "operation budget");
  const timeout = Math.min(remaining, cmd.includes("psql") ? 10000 : 60000);
  const result = spawnSync(cmd[0], cmd.slice(1), {
    cwd:"/", input:data, timeout, encoding:"utf8", maxBuffer:4*1024*1024,
    env: {PATH:"/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", LANG:"C.UTF-8", LC_ALL:"C.UTF-8"},
  });
  if (result.error || result.signal || result.status !== 0 || stale) {
    const output = String(result.stderr)+" "+String(result.stdout);
    if (stale && !result.error && !result.signal && result.status > 0 &&
        /revision_conflict|expected revision no longer matches|revision (?:mismatch|conflict)|the page changed since expected_revision was read/i.test(output)) return "";
    report.exit = result.status;
    report.categories = [...new Set(output.toLowerCase().match(/revision_conflict|revision_required|page_body_segmented|page_not_found|writer_|certificate|usage|invalid|syntax|conflict|unreachable|not found|denied|missing|timeout|permission|authentication|unknown|refused|unsupported|provider|budget|pending|ambiguous|unavailable|database|connection|incompatible|quarantined|failed/g))];
    must(false, stale ? "expected exact stale revision refusal" : "subprocess");
  }
  return result.stdout.trim();
}

function cli(args,input="",stale=false) {
  return run(["gosu","gbrain","env","HOME="+home,"GBRAIN_HOME="+home,"AIO_APPDATA="+(home.startsWith("/data/")?"/data/aio":""),"GBRAIN_BRAIN_ID=host","gbrain",...args],input,stale);
}

function db(query) {
  const database = process.env.POSTGRES_DB || "gbrain";
  must(/^[a-zA-Z][a-zA-Z0-9_]{0,62}$/.test(database), "lab database name");
  return JSON.parse(run(["gosu","postgres","psql","-XwAtq","-h","/run/postgresql","-p","5432","-U","postgres","-v","ON_ERROR_STOP=1","-d",database],
    "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\nSET LOCAL statement_timeout='6s';\nSET LOCAL search_path=pg_catalog,public;\n"+query+";\nROLLBACK;\n"));
}

function gate() {
  stage = "lab guard";
  must(!!process.versions.bun && process.getuid() === 0 && existsSync("/.dockerenv"), "nested Docker and Bun");
  must(/^@SESSION@$/.test(lab||''), "explicit lab selector");
  must(["seed","verify","post"].includes(phase), "phase");
  must(phase==="seed" ? !revisionExpected : /^[a-f0-9]{64}$/.test(revisionExpected), "external baseline digest");
  report.mode=phase;
  report.version="0.60."+version+".0";
  const mountLines = readFileSync("/proc/self/mountinfo","utf8").split("\n").map(line=>line.split(" "));
  for (const path of ["/source/brain","/data/aio"])
    must(mountLines.filter(fields=>fields[4]===path && fields[5].split(",").includes("rw")).length===1,"fresh dedicated mounts");
  must(!readFileSync("/proc/net/route","utf8").split("\n").some(line=>line.trim().split(/\s+/)[1]==="00000000"), "no default route");
  if (existsSync("/proc/net/ipv6_route")) must(!readFileSync("/proc/net/ipv6_route","utf8").split("\n").some(line=>{
    const cols=line.trim().split(/\s+/);return cols[0]==="0".repeat(32)&&cols[1]==="00"&&cols.at(-1)!=="lo";
  }),"no IPv6 default route");
  must(!Object.keys(process.env).some(k=>/(?:_API_KEY|_BASE_URL|^BRAIN_GIT_PUSH_(?:URL|TOKEN)|^GBRAIN_EXTRA_ENV|^GBRAIN_EXTRA_CONFIG)$/.test(k)&&process.env[k]), "no provider keys or overrides");
  must(!/^(?:true|yes|on|1)$/i.test(process.env.AIO_BACKGROUND_TASKS||""), "AIO scheduler off");
  must(JSON.parse(readFileSync("/opt/gbrain/package.json","utf8")).version===report.version, "runtime identity");
  const cfg=JSON.parse(readFileSync(join(home,".gbrain/config.json"),"utf8"));
  must(cfg.engine==="postgres" && !cfg.remote && !cfg.remote_url, "local PostgreSQL brain");
  if (cfg.database_url) must(["localhost","127.0.0.1"].includes(new URL(cfg.database_url).hostname),"loopback database");
  {
    must(cfg.embedding_disabled===true && !existsSync("/run/gbrain-aio/scheduled"), "fresh keyword-only lab");
    must(readFileSync("/run/gbrain-aio/ready","utf8").trim()===source, "setup ready");
  }
  stage = "source and capacity";
  const q = db("SELECT json_build_object('sources',(SELECT json_agg(id ORDER BY id) FROM sources),'path',(SELECT local_path FROM sources WHERE id='default' AND archived IS FALSE AND COALESCE(config->>'mirror_read_only','false')='false'),'pages',(SELECT count(*) FROM pages),'hits',(SELECT count(*) FROM pages WHERE slug='"+slug+"'),'routes',(SELECT count(*) FROM slug_aliases WHERE alias_slug='"+slug+"'),'aliases',(SELECT count(*) FROM page_aliases WHERE slug='"+slug+"' AND source_id<>'default'),'db_bytes',pg_database_size(current_database()))");
  must(Array.isArray(q.sources) && q.sources.includes(source) && q.sources.every(x=>["default","conversations","brain","my-brain"].includes(x)) && q.pages<=32, "dedicated fixture only");
  must(q.hits===(phase==="seed"?0:1) && q.routes===0 && q.aliases===0,"scope and uniqueness");
  must(typeof q.path==="string" && q.path.startsWith("/"),"file-backed source");
  fixtureDir=realpathSync(q.path);
  must(fixtureDir==="/source/brain","isolated source path");
  file=join(fixtureDir,slug+".md");
  for (const path of [join(fixtureDir,"notes"),file]) {
    try { const st=lstatSync(path); must(!st.isSymbolicLink() && (path===file ? phase!=="seed"&&st.isFile()&&st.nlink===1 : st.isDirectory()),"path collision or link"); }
    catch (e) { if (e.code!=="ENOENT") throw e; }
  }
  report.db_before=q.db_bytes;
  report.bun=process.versions.bun;
}

// Query published generations exactly as the engine does (gen_to is exclusive).
// PostgreSQL recomputes each text SHA-256 and ordered regional digests in one
// read-only snapshot. No old or current body text leaves the server via SQL.
const auditSQL = `
WITH live AS (
  SELECT * FROM pages WHERE source_id='default' AND slug='notes/aio-segment-xxmjeihj' AND deleted_at IS NULL
), editions AS (
  SELECT 0 AS history_id, id AS page_id, body_storage,body_generation,body_bytes,knowledge_revision,content_hash,frontmatter FROM live
  UNION ALL
  SELECT v.id,v.page_id,v.body_storage,v.body_generation,v.body_bytes,v.knowledge_revision,v.content_hash,v.frontmatter
    FROM page_versions v JOIN live p ON p.id=v.page_id
), parts AS (
  SELECT e.history_id, m.seq, m.byte_start, m.byte_len, m.region, m.sha256, t.body,
    t.byte_len AS text_bytes,
    COALESCE(sum(m.byte_len) OVER(PARTITION BY e.history_id ORDER BY m.seq ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) AS prior
  FROM editions e JOIN page_body_manifest m ON m.page_id=e.page_id
    AND m.source_id='default' AND m.staging_id IS NULL AND m.gen_from<=e.body_generation AND (m.gen_to IS NULL OR m.gen_to>e.body_generation)
    JOIN page_segment_texts t ON t.source_id=m.source_id AND t.sha256=m.sha256
), groupset AS (
  SELECT history_id, count(*) AS segments, count(DISTINCT seq) AS sequence_count, sum(byte_len) AS bytes,
    bool_and(prior=byte_start AND text_bytes=byte_len AND octet_length(body)=byte_len AND sha256(body)=sha256) AS intact,
    encode(sha256(string_agg(body,''::bytea ORDER BY seq) FILTER (WHERE region='truth')),'hex') AS truth,
    encode(sha256(string_agg(body,''::bytea ORDER BY seq) FILTER (WHERE region='timeline')),'hex') AS timeline,
    encode(sha256(string_agg(sha256,''::bytea ORDER BY seq)),'hex') AS manifest
  FROM parts GROUP BY history_id
)
SELECT json_build_object(
  'pages',(SELECT count(*) FROM pages WHERE slug='notes/aio-segment-xxmjeihj'),
  'segments',(SELECT segment_count FROM live),
  'versions',(SELECT json_agg(row_to_json(v) ORDER BY v.body_generation) FROM (
    SELECT e.history_id,e.page_id,e.body_storage,e.body_generation,e.body_bytes,e.knowledge_revision,e.content_hash,
      e.frontmatter->'aliases' AS names,g.segments,g.sequence_count,g.bytes,g.intact,g.truth,g.timeline,g.manifest
      FROM editions e LEFT JOIN groupset g USING (history_id)) v),
  'dates',(SELECT json_agg(json_build_array(t.date::text,t.source,t.summary) ORDER BY t.date,t.id)
    FROM timeline_entries t JOIN live p ON p.id=t.page_id),
  'aliases',(SELECT json_agg(a.alias_norm ORDER BY a.alias_norm COLLATE "C") FROM page_aliases a JOIN live p ON a.slug=p.slug AND a.source_id=p.source_id),
  'foreign',(SELECT count(*) FROM page_aliases WHERE source_id<>'default' AND slug='notes/aio-segment-xxmjeihj'),
  'chunks',(SELECT count(*) FROM content_chunks c JOIN live p ON c.page_id=p.id),
  'embedding_count',(SELECT count(c.embedding) FROM content_chunks c JOIN live p ON c.page_id=p.id),
  'db_bytes',pg_database_size(current_database()))`;

function readWindow(cursor) {
  const flags=["get",slug,"--source-id",source,"--json","--body","window","--view","markdown","--max-bytes","524288"];
  if (cursor) flags.push("--cursor",cursor);
  return JSON.parse(cli(flags));
}

export function assemble(n, reader) {
  let offset=0, cursor, rev, sha, total;
  const pieces=[];
  do {
    must(pieces.length<6,"window count");
    const row=reader(cursor);
    must(row.slug===slug && row.source_id===source && row.body_storage==="segmented" &&
      row.view==="markdown" && row.body==="window", "window route and storage");
    if (!pieces.length) {
      rev=row.revision;
      total=row.size.total_bytes;
      sha=row.size.sha256;
      must(typeof rev==="string" && rev.length>0 && rev.length<=512, "opaque revision available");
      must(total>1048576 && total<1300000 && /^[0-9a-f]{64}$/.test(sha), "reported length and SHA-256");
    }
    const win=row.window;
    must(row.revision===rev && row.size.total_bytes===total && row.size.sha256===sha,"window identity");
    must(win.byte_start===offset && win.byte_end<=total && win.byte_end>offset &&
      byteCount(win.text)===win.byte_end-offset && byteCount(win.text)<=524288,"continuous UTF-8 windows");
    offset=win.byte_end;
    pieces.push(win.text);
    cursor=row.next_cursor;
    must(offset<total ? typeof cursor==="string" && cursor.length>0 && cursor.length<4096 : !cursor,"cursor completeness");
  } while (cursor);
  const raw=pieces.join("");
  const {truth,timeline}=payload(n);
  must(hash(raw)===sha && byteCount(raw)===total && offset===total, "joined Markdown digest");
  must(raw.includes(truth) && raw.includes(timeline) && aliases.every(a=>raw.includes(a)), "written Markdown and aliases");
  return {rev,sha,total,window_count:pieces.length,raw};
}

const expectedNames = aliases.map(a=>a.toLowerCase()).sort();
export function verifyEditions(data,n) {
  must(data.pages===1 && data.foreign===0, "unique slug and no foreign aliases");
  must(data.versions?.length===n+1,"retained versions");
  const seen=new Set();
  let prev=0;
  const versions=data.versions.map((entry,k)=>{
    const {truth,timeline}=payload(k);
    const count=byteCount(truth)+byteCount(timeline);
    must(entry.body_storage==="segmented" && entry.bytes===count && entry.body_bytes===count, "segmented stored lengths");
    must(entry.segments>=3 && entry.segments===entry.sequence_count && entry.intact===true, "manifest and segment hashes");
    must(entry.truth===hash(truth) && entry.timeline===hash(timeline),"complete stored generation");
    must(k===n ? entry.history_id===0 : entry.history_id>0, "edition ordering");
    must(entry.body_generation>prev && typeof entry.knowledge_revision==="string" && entry.knowledge_revision.length>0 &&
      !seen.has(entry.knowledge_revision) && !!entry.content_hash,"distinct generation and revision");
    must(Array.isArray(entry.names) && fingerprint(entry.names.slice().sort())===fingerprint(aliases.slice().sort()),"preserved frontmatter aliases");
    prev=entry.body_generation;
    seen.add(entry.knowledge_revision);
    return {revision_sha256:hash(entry.knowledge_revision),history_id:entry.history_id,body_bytes:count,
      truth_sha256:entry.truth,timeline_sha256:entry.timeline,segments:entry.segments,manifest_sha256:entry.manifest,
      identity_sha256:fingerprint([entry.page_id,entry.body_generation,entry.knowledge_revision,entry.content_hash,entry.names])};
  });
  must(data.segments===versions.at(-1).segments,"live segment count");
  must(data.embedding_count===0,"no model output");
  return versions;
}

export function fields(text) {
  must(text.startsWith("---\n"),"front matter required");
  const end=text.indexOf("\n---\n",4);
  must(end>4 && end<4096,"bounded front matter");
  const rows=[];
  for(const line of text.slice(4,end).split("\n")){
    const m=/^([A-Za-z0-9_./-]+):/.exec(line);
    if(m){
      must(!rows.some(x=>x[0]===m[1]),"unique field");
      rows.push([m[1],line]);
    } else {
      must(rows.length && /^\s+/.test(line),"indented multivalue field");
      rows.at(-1)[1]+="\n"+line;
    }
  }
  return {body:text.slice(end), names:rows.map(r=>r[0]), sorted:rows.sort()};
}

function confirm(n) {
  stage="read segmented generations "+n;
  let data;
  const end=Date.now()+12000;
  do {
    data=db(auditSQL);
    if (data.versions?.length===n+1 && data.dates?.length===n+1 && data.aliases?.length>=2 && existsSync(file)) break;
    Bun.sleepSync(1100);
  } while (Date.now()<end);
  report.last_counts={versions:data.versions?.length||0,aliases:data.aliases?.length||0,timeline:data.dates?.length||0,
    chunks:data.chunks,embeddings:data.embedding_count,manifest_entries:data.segments};
  const versions=verifyEditions(data,n);
  stage="derived dates and aliases "+n;
  must(data.aliases && expectedNames.every(a=>data.aliases.includes(a)),"normalized alias projection");
  const events=observations.slice(0,n+1).map((text,k)=>["2026-11-"+(11+k),"Field station",text]);
  must(fingerprint(data.dates)===fingerprint(events),"dated timeline rows");
  stage="read native windows "+n;
  const current=assemble(n,readWindow);
  must(hash(current.rev)===versions.at(-1).revision_sha256,"current revision and database agree");
  stage="canonical file "+n;
  const st=lstatSync(file);
  must(st.isFile() && st.nlink===1 && st.size>1048576 && st.size<1300000 && realpathSync(file)===file,"canonical file");
  const stored=readFileSync(file);
  const left=fields(stored.toString()), right=fields(current.raw);
  must(left.body===right.body && fingerprint(left.sorted)===fingerprint(right.sorted),
       "full raw Markdown and CLI rendering must match except header order");
  report["order"+n]={exact:hash(stored)===current.sha,stored:left.names,rendered:right.names};
  const expected=payload(n);
  must(stored.includes(expected.truth) && stored.includes(expected.timeline) && aliases.every(a=>stored.includes(a)), "file body and aliases");
  stage="native history "+n;
  // Database confirms slug is unique across all sources before reading history.
  const rows=JSON.parse(cli(["history",slug,"--json","--limit","5"]));
  must(Array.isArray(rows) && fingerprint(rows.map(x=>Number(x.id)))===fingerprint(versions.slice(0,-1).reverse().map(x=>x.history_id)), "native version IDs");
  const core={source,versions,file_sha256:hash(stored),file_bytes:st.size,
    date_count:events.length,dates_sha256:fingerprint(data.dates),aliases_sha256:fingerprint(data.aliases)};
  const proof={...core,proof_sha256:fingerprint(core),markdown_sha256:current.sha,
    markdown_bytes:current.total,windows:current.window_count,exact_file_render:hash(stored)===current.sha,
    db_bytes:data.db_bytes,chunks:data.chunks,embeddings:data.embedding_count};
  return {proof,rev:current.rev,raw:current.raw};
}

export function editCommand(runtime,raw,rev,changes) {
  const common=["--source-id",source,"--request-id",randomUUID(),"--expected-revision",rev];

  return [["edit",slug,...common,"--edits",JSON.stringify(changes)],""];
}

function postEdit(n,before) {
  stage="native revision-checked edit "+(n+1);
  const [values,input]=editCommand(version,before.raw,before.rev,edits(n));
  report.edit_command=values[0];
  cli(values,input);
  const after=confirm(n+1);
  must(after.rev!==before.rev && before.proof.versions.every((v,i)=>{
    const saved=after.proof.versions[i];
    return saved.identity_sha256===v.identity_sha256 && saved.manifest_sha256===v.manifest_sha256;
  }),"preserved prior edition and rotated revision");
  stage="reject stale update";
  const [staleFlags,staleInput]=editCommand(version,after.raw,before.rev,
    [{old_text:"Outer marker XXmjeihJ.",new_text:"Unexpected stale update."}]);
  cli(staleFlags,staleInput,true);
  stage="no stale effects";
  const reread=db(auditSQL);
  must(fingerprint(verifyEditions(reread,n+1))===fingerprint(after.proof.versions) &&
    fingerprint(reread.dates)===after.proof.dates_sha256 && fingerprint(reread.aliases)===after.proof.aliases_sha256 &&
    hash(readFileSync(file))===after.proof.file_sha256,"no changes from refused edit");
  report.stale_rejected=true;
  return after;
}

function main() {
  process.umask(0o077);
  gate();
  let state;
  if (phase==="seed") {
    stage="native create";
    cli(["put",slug,"--source-id",source,"--request-id",randomUUID(),"--content-origin","tool_output"],payload(0).full);
    state=confirm(0);
    report.before=state.proof;
    state=postEdit(0,state);
  } else {
    stage="restore precondition";
    const count=db("SELECT count(*) FROM page_versions v JOIN pages p ON v.page_id=p.id WHERE p.source_id='default' AND p.slug='notes/aio-segment-xxmjeihj'");
    must(count===1||count===2,"seeded version count");
    state=confirm(count);
    report.before=state.proof;
    must(state.proof.proof_sha256===revisionExpected,"restored content and revision identity");
    report.external_digest_match=true;
    if (phase==="post") {
      must(count===1,"post once only");
      state=postEdit(1,state);
    }
  }
  report.after=state.proof;
  report.db_growth=state.proof.db_bytes-report.db_before;
  report.ok=true;
}

if (import.meta.main) {
  try { main(); }
  catch { report.ok=false; report.failed_stage=stage; process.exitCode=1; }
  report.elapsed_ms=Date.now()-start;
  const a=report.after;
  console.log(JSON.stringify({ok:report.ok,mode:phase,stage:report.failed_stage,check:report.check,
    categories:report.categories,exit:report.exit,counts:report.last_counts,elapsed:report.elapsed_ms,
    first:report.order0,second:report.order1,third:report.order2,
    bytes:a?.file_bytes,disk:a?.file_sha256,render:a?.markdown_sha256,windows:a?.windows,
    revisions:a?.versions?.length,stale:report.stale_rejected,matched:report.external_digest_match}));
  if(report.ok)console.log("PASS-segment-"+phase,a.proof_sha256);
}
