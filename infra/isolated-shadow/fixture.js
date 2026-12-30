// Deliberately synthetic sparse vectors, for offline concurrency only.
import {createHash} from 'node:crypto'
function features(text){
 const a=Array(768).fill(0)
 a[0]=0.01
 for(const word of new Set(String(text).toLowerCase().match(/[a-z]{4,}/g) || [])){
   const h=createHash('sha256').update(word).digest()
   a[h.readUInt32BE(0)%767+1]+=h[4]<128?-1:1
 }
 return a
}
Bun.serve({hostname:'127.0.0.1',port:11434,async fetch(req){
 const b=await req.json()
 if(!new URL(req.url).pathname.endsWith('/embeddings')||b.model!=='embeddinggemma')return new Response('',{status:400})
 const items=Array.isArray(b.input)&&typeof b.input[0]!=='number'?b.input:[b.input]
 return Response.json({object:'list',model:b.model,usage:{prompt_tokens:4,total_tokens:4},data:items.map((item,index)=>({index,object:'embedding',embedding:features(item)}))})
}})
