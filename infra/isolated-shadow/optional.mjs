import {configureGateway,chat,embed} from '/opt/gbrain/src/core/ai/gateway.ts';
let calls=0;
const relay=Bun.serve({hostname:'127.0.0.1',port:0,fetch(req){calls++;return Response.json({error:{message:'optional offline',type:'server_error'}},{status:503})}});
try{
 const model='ollama:synthetic';
 configureGateway({base_urls:{ollama:'http://127.0.0.1:'+relay.port+'/v1'},env:{},chat_model:model,chat_fallback_chain:[]});
 let denied=false;
 try{await chat({model,messages:[{role:'user',content:'Synthetic test'}],maxTokens:5,abortSignal:AbortSignal.timeout(8000)})}catch{denied=true}
 console.log('OBS optional',denied,calls);
 if(!denied||!calls)throw Error('chat');
 configureGateway({base_urls:{ollama:'http://127.0.0.1:11434/v1'},env:{},embedding_model:'ollama:embeddinggemma-2:740m',embedding_dimensions:768,chat_fallback_chain:[]});
 const [v]=await embed(['Synthetic recovery'],{maxRetries:0,abortSignal:AbortSignal.timeout(8000)});
 if(v.length!==768||!v.every(Number.isFinite))throw Error('embed');
 console.log('OBS optional-recovery');
}finally{relay.stop(true)}
