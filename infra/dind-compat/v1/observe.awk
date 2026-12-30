# Only accept an ordered sequence. Never propagate a credential-bearing line.
function fail(){bad=1;exit 3}
function expect(v){if(stage!=v)fail();stage++}
BEGIN{stage=0;count=split(keys,a,","); kk=1; cycle=1}
$1=="OBS" && $2=="start"{
 expect(0);id=$3;mode=$4;start=$5
 if("k"id!="k"a[kk] || length(id)!=2 || NF!=5 || start!~/^[0-9]+$/ || start<prev)fail()
 if(id=="00"){if(mode!=(cycle==1?"fresh":"verify"))fail()}
 else if(mode!=(cycle==1?"write":cycle==2?"edit":"verify"))fail()
}
$1=="OBS" && $2=="ready"{
 expect(1);schema=$4;ready=$5
 if($3!=id || NF!=5 || schema!=(mode=="write"?(legacy?343:362):364) || ready!~/^[0-9]+$/ || ready>130)fail()
}
$0=="HTTP /mcp 401"{if(legacy)fail();expect(2)}
$1=="OBS" && $2=="writer"{
 if(!legacy || $3!=id || $4!=mode)fail()
 expect(2);stage=7
}
$1=="OBS" && $2=="source"{expect(3);if($3!=mode)fail()}
$0=="OBS OAuth 0"{expect(4)}
$0=="read disk scopes 0"{expect(5);if(mode=="write"||mode=="verify")stage++}
$0=="OBS stale denied 0"{expect(6)}
$1=="OBS" && $2=="tested"{expect(7);if($3!=mode)fail()}
$1=="OBS" && $2=="peak"{
 expect(8);peak=$4
 if(NF!=4 || $3!=id || peak!~/^[0-9]+$/ || peak<=0 || peak>4294967296)fail()
}
$1=="OBS" && $2=="latency"{
 expect(9);stop=$4
 if(NF!=4 || $3!=id || stop!~/^[0-9]+$/ || stop>90)fail()
}
$1=="OBS" && $2=="stopped"{
 expect(10)
 if(NF!=5 || $3!=id || $4!=mode || $5!~/^[0-9]+$/ || ($5-start)<ready+stop-1)fail()
 print id,mode,schema,start,$5,ready,stop,peak
 prev=$5
 if(mode!="verify"){cycle++;stage=0}
}
$1=="OBS" && $2=="lifecycle"{expect(11);if($3!=id)fail();stage=0;cycle=1;kk++}
$0=="PASS-"phase {if(kk!=count+1)fail();expect(0)}
END{if(bad || stage!=1 || kk!=count+1)exit 4}
