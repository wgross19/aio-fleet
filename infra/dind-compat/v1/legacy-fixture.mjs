import {createHash} from 'node:crypto'
Bun.serve({hostname:'127.0.0.1',port:11434,async fetch(req){
 const b=await req.json()
 if(!new URL(req.url).pathname.endsWith('/embeddings')||b.model!=='embeddinggemma')return new Response('',{status:400})
 const items=Array.isArray(b.input)&&typeof b.input[0]!=='number'?b.input:[b.input]
 return Response.json({object:'list',model:b.model,usage:{prompt_tokens:4,total_tokens:4},data:items.map((item,index)=>({index,object:'embedding',embedding:[...createHash('shake256',{outputLength:768}).update(JSON.stringify(item)).digest()].map(x=>(x-127.5)/2048)}))})
}})
