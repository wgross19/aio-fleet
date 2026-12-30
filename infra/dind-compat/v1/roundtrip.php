<?php
// Scope is only the synthetic inputs. No endpoint, plugins, shell or daemon access.
require '/bundle/native.php';
$docroot='/usr/local/emhttp';
$var=['NAME'=>'isolated','timeZone'=>'UTC'];
$driver=['none'=>'none','bridge'=>'bridge'];
$subnet=['bridge'=>[],'none'=>[]];
umask(0077);
function demand($ok,$what) { if (!$ok) throw new RuntimeException($what); }
function save_form($a) {
    $post=['TSstatedir'=>''];
    foreach ($a as $key=>$value) {
        if ($key!='Config') $post['cont'.$key]=$value;
    }
    foreach ($a['Config'] as $row) {
        foreach ($row as $k=>$v) $post['conf'.$k][]=$v;
    }
    $before=time();
    $xml=postToXML($post);
    $after=time();
    demand(preg_match_all('~<DateInstalled>([1-9][0-9]{9})</DateInstalled>~',$xml,$matches)===1,'install timestamp');
    $installed=(int)$matches[1][0];
    demand($before <= $installed && $installed <= $after,'install time outside save');
    return $xml;
}
function trial($name,$net) {
    $xml=file_get_contents('/bundle/'.$name.'.xml');
    $xml=str_replace(['TEST_ADMIN','TEST_POSTGRES'],[bin2hex(random_bytes(24)),bin2hex(random_bytes(24))],$xml);
    if ($net=='bridge') $xml=str_replace('<Network>none</Network>','<Network>bridge</Network>',$xml);
    $a=xmlToVar($xml);
    $p='/tmp/user-'.$name.'.xml';
    $saved=save_form($a);
    demand(file_put_contents($p,$saved)===strlen($saved),'write');
    $b=xmlToVar($p);
    demand($a['Config']===$b['Config'],'save');
    demand(xmlToVar(save_form($b))['Config']===$b['Config'],'second save');
    $cmd=xmlToCommand($p);
    demand($cmd===xmlToCommand($xml) && $cmd===xmlToCommand(save_form($b)),'update');
    unlink($p);
    return [$saved,$cmd,$b['Config']];
}
$out=[];
foreach (glob('/bundle/??.xml') as $filename) {
    $key=basename($filename,'.xml');
    foreach (['none','bridge'] as $net) $out['case'.$key][$net]=trial($key,$net);
}
demand(count($out)==13,'case count');
// Characterize native loss without launching the affected inputs.
$test=file_get_contents('/bundle/01.xml');
$loss=xmlToVar(str_replace('TEST_POSTGRES','left&lt;x&gt;right',$test));
demand(array_column($loss['Config'],'Value','Target')['POSTGRES_PASSWORD']!=='left<x>right','tag normalization');
$space=xmlToCommand(str_replace('TEST_POSTGRES','left  right',$test));
demand(!str_contains($space[0],'left  right') && str_contains($space[0],'left right'),'space collapse');
echo json_encode($out,JSON_THROW_ON_ERROR);
