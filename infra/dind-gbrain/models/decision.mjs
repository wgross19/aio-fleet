import {configureGateway,chat,expand,embed,decide} from '/opt/gbrain/src/core/ai/gateway.ts';
const url='http://127.0.0.1:11434/v1';
configureGateway({base_urls:{ollama:url,typesafe:url},env:{TYPESAFE_API_KEY:'ollama'},embedding_model:'ollama:embeddinggemma-2:740m',embedding_dimensions:768,chat_fallback_chain:[]});
import {loadDecideConfig} from '/opt/gbrain/src/core/ai/decide/index.ts';
const provider='typesafe:d1-omni',config=await loadDecideConfig(null);
config.consent.query=true; config.pricingOverrides={[provider]:{input:0,output:0}};
async function one(){const r=await decide({slot:'intent',lane:'background',callSite:'synthetic',provider,state:{message:{class:'query',text:'Hello, good morning!'}},questions:[{id:'yes',kind:'noul',instructions:'Does the message contain a greeting?'},{id:'no',kind:'noul',instructions:'Does the message mention a red bicycle?'}]},{engine:null,config});
console.log('native decision',r.model_resolved,r.batches,r.answers.yes?.p,r.answers.no?.p);if(!['d1-omni','d1-omni:latest'].includes(r.model_resolved)||r.batches!==1||!(r.answers.yes?.p>0.5&&r.answers.no?.p<0.5))throw Error('decision failed')}
await one();console.log("PASS-systemone")
