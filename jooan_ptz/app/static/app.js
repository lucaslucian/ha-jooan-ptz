'use strict';

let lastData=null;
let authenticated=false;
let activeDirection=null;
let statusTimer=null;
let ptzSequence=0;
let homeBusy=false;
const homeLabels={
  waiting:'Aguardando consulta.',
  aligned:'Câmera na posição salva.',
  empty:'Nenhuma referência salva.',
  returning:'Retorno solicitado. Aguardando leitura da posição.',
  missed:'A câmera ainda está fora da posição salva.',
  error:'Falha na verificação. Consulte o log do App.'
};
let ptzHoldGeneration=0;
let manualSnapshotBusy=false;
let ptzSnapshotRequests=0;
let videoSession=null;
const snapshotUrls={0:null,1:null};
const STATUS_REFRESH_MS=5000;
const PTZ_SNAPSHOT_INTERVAL_MS=1000;

const ingressBase=new URL(window.location.href);
ingressBase.search='';
ingressBase.hash='';
if(!ingressBase.pathname.endsWith('/'))ingressBase.pathname+='/';

const ptzClient=(globalThis.crypto?.randomUUID?.()||('ptz-'+Math.random().toString(36).slice(2)));

const $=id=>document.getElementById(id);
const api=path=>new URL(path,ingressBase).toString();
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const esc=value=>String(value??'')
  .replaceAll('&','&amp;')
  .replaceAll('<','&lt;')
  .replaceAll('>','&gt;')
  .replaceAll('"','&quot;')
  .replaceAll("'","&#039;");

function formatTime(value){
  if(!value)return '—';
  try{return new Date(Number(value)*1000).toLocaleString('pt-BR')}catch(_){return '—'}
}

function settingValue(value){
  if(value===null||value===undefined)return '—';
  if(typeof value==='boolean')return value?'true':'false';
  if(typeof value==='object'){
    try{return JSON.stringify(value)}catch(_){return String(value)}
  }
  return String(value);
}

function ptzUrl(command,sequence){
  const url=new URL(api('api/ptz/'+command));
  url.searchParams.set('client',ptzClient);
  url.searchParams.set('seq',String(sequence));
  if(command!=='stop'){
    url.searchParams.set('speed',String($('ptzSpeed')?.value||'0.4'));
    url.searchParams.set('duration_ms','280');
  }
  return url.toString();
}

function setHealth(data){
  const badge=$('headerStatus');
  const banner=$('statusBanner');
  const ready=!!data.online&&!!data.authenticated;
  const authPending=!!data.online&&!data.authenticated;
  const authRecovering=authPending&&!!data.last_auth_success;

  badge.className='health-badge '+(ready?'health-online':authPending?'health-warning':'health-offline');
  badge.innerHTML='<span class="health-dot"></span><span>'+
    (ready
      ?(data.service_degraded?'Online · serviço instável':'Online')
      :authRecovering?'Online · revalidando sessão'
      :authPending?'Online · autenticação pendente':'Offline')+
    '</span>';

  if(!data.online){
    banner.className='status-banner bad';
    banner.textContent='Offline · mantendo os últimos dados conhecidos e bloqueando novas capturas.';
  }else if(!data.authenticated){
    banner.className='status-banner warning';
    banner.textContent=data.last_auth_success
      ?'LAN acessível · sessão anterior conhecida; revalidando CGI.'
      :'LAN acessível · aguardando primeira validação CGI.';
  }else if(data.service_degraded){
    banner.className='status-banner warning';
    banner.textContent='Autenticação preservada · serviço da câmera respondeu de forma instável na última validação.';
  }else if(data.validation_running){
    banner.className='status-banner warning';
    banner.textContent='Validação em andamento · mídia e PTZ temporariamente protegidos.';
  }else if(activeDirection){
    banner.className='status-banner warning';
    banner.textContent='PTZ em movimento.';
  }else if(ptzSnapshotRequests>0){
    banner.className='status-banner warning';
    banner.textContent='Atualizando posição do PTZ · nenhuma sessão de vídeo contínua aberta.';
  }else if(manualSnapshotBusy){
    banner.className='status-banner warning';
    banner.textContent='Capturando snapshot · outras ações de mídia aguardam a conclusão.';
  }else if(videoSession){
    banner.className='status-banner ok';
    banner.textContent='Substream original ao vivo · PTZ disponível.';
  }else{
    banner.className='status-banner ok';
    banner.textContent='Autenticada · PTZ pronto · vídeo e imagens sob demanda.';
  }

  const device=data.device_info||{};
  const model=device.model||'Câmera local';
  $('headerTitle').textContent=model;
  $('headerSubtitle').textContent='Duas lentes · controle pela rede local';
}

function renderFeedMeta(data,channel){
  const channelId='ch'+String(channel).padStart(2,'0');
  const path='/live/'+channelId+'_1';
  const isPtz=(Number(data?.ptz_channel)===channel)||(data?.ptz_channel==null&&channel===0);
  const meta=$('feedMeta'+channel);
  meta.innerHTML=[
    'Substream original',
    path,
    isPtz&&!videoSession?'Preview por frame · máx. 1 FPS':null
  ].filter(Boolean).map(value=>'<span class="meta-pill">'+esc(value)+'</span>').join('');
}

function ptzPreviewChannel(data=lastData){
  return Number(data?.ptz_channel)===1?1:0;
}

function renderGeneralInfo(data){
  const device=data.device_info||{};
  const clock=data.time_sync||{};
  const clockLabels={disabled:'Desligada',in_sync:'Em dia',synchronized:'Corrigida',unsupported:'Firmware incompatível',error:'Falha'};
  const rows=[
    ['Firmware',/^\d+$/.test(device.firmware_version||'')
      ?[24,16,8,0].map(shift=>String((Number(device.firmware_version)>>>shift)&255).padStart(2,'0')).join('.')
      :device.firmware_version||'—'],
    ['Fuso',device.timezone||'—'],
    ['Último contato',formatTime(data.last_seen)],
    ['Sincronização UTC',clockLabels[clock.status]||'Aguardando']
  ];
  $('generalInfo').innerHTML=rows.map(([label,value])=>
    '<div class="info-row"><span>'+esc(label)+'</span><strong>'+esc(value)+'</strong></div>'
  ).join('');
}

function renderControl(data){
  renderFeedMeta(data,0);
  renderFeedMeta(data,1);
  renderGeneralInfo(data);

  const frameChannel=ptzPreviewChannel(data);
  for(const channel of [0,1]){
    const isPtz=channel===frameChannel;
    const tile=$('feedTile'+channel);
    const title=$('feedTitle'+channel);
    const marker=$('feedPtzMarker'+channel);
    if(tile)tile.classList.toggle('feed-tile-ptz',isPtz);
    if(title)title.textContent='Lente '+(channel+1)+' · ch'+String(channel).padStart(2,'0')+(isPtz?' · PTZ':'');
    if(marker)marker.hidden=!isPtz;
  }

  $('ptzState').textContent=data.ptz_moving?'Em movimento':'Parado';
  $('ptzState').className='badge '+(data.ptz_moving?'warning':'neutral');


  const frameBadge=$('ptzFrameBadge');
  if(frameBadge){
    frameBadge.textContent=videoSession?'Vídeo · FPS originais':activeDirection
      ?'Capturando · Lente '+(frameChannel+1)+' · 1 FPS'
      :'Preview PTZ · Lente '+(frameChannel+1)+' · 1 FPS';
    frameBadge.className='badge '+(activeDirection?'warning':'neutral');
  }

  const transport=data.ptz_last_transport;
  const badge=$('ptzTransportBadge');
  if(transport==='onvif'){
    badge.textContent='ONVIF · velocidade ativa';
    badge.className='badge success';
  }else if(transport==='cgi-fallback'){
    badge.textContent='CGI · fallback';
    badge.className='badge warning';
  }else if(data.ptz_onvif_available){
    badge.textContent='ONVIF preferido';
    badge.className='badge success';
  }else{
    badge.textContent='CGI PTZ';
    badge.className='badge neutral';
  }
}

function enableControls(data){
  const ready=!!data.online&&!!data.authenticated&&!data.validation_running;
  const ptzEnabled=ready&&!manualSnapshotBusy;
  document.querySelectorAll('[data-dir]').forEach(button=>button.disabled=!ptzEnabled);
  $('stop').disabled=!ptzEnabled;
  $('ptzSpeed').disabled=!ptzEnabled;
  const compatible=data.device_info?.model==='JA-A12' && data.device_info?.firmware_version==='84025202';
  document.querySelectorAll('[data-home]').forEach(button=>{
    button.disabled=!ptzEnabled||!compatible||!!activeDirection||data.ptz_moving||homeBusy;
  });
  $('homeState').textContent=homeLabels[data.home_position]||'';

  const mediaBusy=manualSnapshotBusy||!!activeDirection||ptzSnapshotRequests>0||!!videoSession;
  $('refreshSnapshots').disabled=!ready||mediaBusy;
  document.querySelectorAll('[data-snapshot-channel]').forEach(button=>{
    button.disabled=!ready||mediaBusy;
  });
  document.querySelectorAll('[data-video-channel]').forEach(button=>{
    const own=videoSession?.channel===Number(button.dataset.videoChannel);
    button.disabled=!own&&(!ready||manualSnapshotBusy||ptzSnapshotRequests>0||!!videoSession);
    button.textContent=own?'Parar vídeo':'Iniciar vídeo leve';
    button.setAttribute('aria-pressed',String(own));
  });
}

function renderAll(data){
  setHealth(data);
  renderControl(data);
  enableControls(data);

  if(data.last_error&&!data.validation_running){
    $('command').textContent='Último erro: '+data.last_error;
  }
}

async function refreshStatus(){
  try{
    const response=await fetch(api('api/status'),{cache:'no-store'});
    if(!response.ok)throw new Error('HTTP '+response.status);
    const data=await response.json();
    lastData=data;
    authenticated=!!data.authenticated;
    renderAll(data);
  }catch(error){
    authenticated=false;
    $('headerStatus').className='health-badge health-offline';
    $('headerStatus').innerHTML='<span class="health-dot"></span><span>App indisponível</span>';
    $('statusBanner').className='status-banner bad';
    $('statusBanner').textContent='App/API indisponível: '+error.message;
  }
}

function setFeedUi(channel,state,message){
  const snapshot=$('snapshotFeed'+channel);
  const empty=$('feedEmpty'+channel);
  const badge=$('feedBadge'+channel);
  const text=$('feedMessage'+channel);

  if(state==='loading'){
    empty.hidden=!!snapshotUrls[channel];
    snapshot.hidden=!snapshotUrls[channel];
    badge.textContent='Capturando';
    badge.className='badge warning';
  }else if(state==='snapshot'){
    snapshot.hidden=false;
    empty.hidden=true;
    badge.textContent='Snapshot';
    badge.className='badge neutral';
  }else if(state==='error'){
    snapshot.hidden=!snapshotUrls[channel];
    empty.hidden=!!snapshotUrls[channel];
    badge.textContent='Falha';
    badge.className='badge danger';
  }else{
    snapshot.hidden=!snapshotUrls[channel];
    empty.hidden=!!snapshotUrls[channel];
    badge.textContent=snapshotUrls[channel]?'Snapshot':'Parado';
    badge.className='badge neutral';
  }

  if(message)text.textContent=message;
  if(lastData)enableControls(lastData);
}

async function loadSnapshotChannel(channel,{ptzPreview=false,finalFrame=false,allowManualBusy=false}={}){
  if(videoSession)return false;
  if(
    !ptzPreview
    && (
      (manualSnapshotBusy&&!allowManualBusy)
      || activeDirection
      || ptzSnapshotRequests>0
    )
  )return false;

  const ownsManualBusy=!ptzPreview&&!allowManualBusy;
  if(ownsManualBusy)manualSnapshotBusy=true;
  if(ptzPreview)ptzSnapshotRequests++;

  if(lastData){
    setHealth(lastData);
    enableControls(lastData);
  }

  const stream='ch'+String(channel).padStart(2,'0')+'_1';
  if(ptzPreview){
    const badge=$('feedBadge'+channel);
    badge.textContent='PTZ · capturando';
    badge.className='badge warning';
    $('feedMessage'+channel).textContent=finalFrame
      ?'Capturando posição final do PTZ...'
      :'Atualizando durante movimento PTZ · máximo 1 frame/s.';
  }else{
    setFeedUi(channel,'loading','Capturando um frame do substream...');
  }

  try{
    const query='?t='+Date.now()+(ptzPreview?'&ptz=1':'');
    const response=await fetch(api('api/snapshot/'+stream+query),{cache:'no-store'});
    if(!response.ok)throw new Error('HTTP '+response.status);
    const blob=await response.blob();
    const objectUrl=URL.createObjectURL(blob);
    const old=snapshotUrls[channel];
    snapshotUrls[channel]=objectUrl;
    const image=$('snapshotFeed'+channel);
    image.src=objectUrl;
    if(old)URL.revokeObjectURL(old);

    const stale=response.headers.get('X-JOOAN-Snapshot')==='stale';
    let message;
    if(ptzPreview){
      message=stale
        ?'PTZ · câmera ocupada; exibindo último frame disponível.'
        :(finalFrame?'PTZ · posição final atualizada.':'PTZ · frame atualizado.');
    }else{
      message=stale?'Snapshot em cache temporário.':'Snapshot atualizado.';
    }
    setFeedUi(channel,'snapshot',message);
    return !stale;
  }catch(error){
    setFeedUi(channel,'error',(ptzPreview?'PTZ · ':'')+'Falha no snapshot: '+error.message);
    return false;
  }finally{
    if(ownsManualBusy)manualSnapshotBusy=false;
    if(ptzPreview)ptzSnapshotRequests=Math.max(0,ptzSnapshotRequests-1);
    if(lastData){
      setHealth(lastData);
      enableControls(lastData);
    }
  }
}

async function refreshSnapshots(){
  if(
    !lastData?.online||
    !lastData?.authenticated||
    manualSnapshotBusy||
    activeDirection||
    ptzSnapshotRequests>0
  )return;

  manualSnapshotBusy=true;
  if(lastData){
    setHealth(lastData);
    enableControls(lastData);
  }
  $('previewMessage').textContent='Atualizando as duas imagens, uma de cada vez...';

  try{
    await loadSnapshotChannel(0,{allowManualBusy:true});
    await sleep(350);
    await loadSnapshotChannel(1,{allowManualBusy:true});
    $('previewMessage').textContent='Snapshots concluídos.';
  }finally{
    manualSnapshotBusy=false;
    if(lastData){
      setHealth(lastData);
      enableControls(lastData);
    }
  }
}

async function ptzSnapshotLoop(direction,generation){
  const channel=ptzPreviewChannel();
  while(
    activeDirection===direction
    && generation===ptzHoldGeneration
    && !document.hidden
  ){
    const started=Date.now();
    await loadSnapshotChannel(channel,{ptzPreview:true});
    const elapsed=Date.now()-started;
    const wait=Math.max(0,PTZ_SNAPSHOT_INTERVAL_MS-elapsed);
    if(wait)await sleep(wait);
  }
}

async function stopPtzAndCaptureFinal(){
  const generation=ptzHoldGeneration;
  await sendPtz('stop');
  const channel=ptzPreviewChannel();
  const delays=[220,900,900];
  for(let index=0;index<delays.length;index++){
    await sleep(delays[index]);
    if(
      generation!==ptzHoldGeneration
      || activeDirection
      || document.hidden
      || !lastData?.online
      || !lastData?.authenticated
    )break;
    await loadSnapshotChannel(channel,{ptzPreview:true,finalFrame:true});
  }
  if(lastData)renderControl(lastData);
}

async function sendPtz(command,keepalive=false){
  if(!authenticated)return null;
  const sequence=++ptzSequence;
  try{
    const response=await fetch(ptzUrl(command,sequence),{method:'POST',keepalive});
    const body=await response.json();
    if(!body.ignored){
      const transport=body.transport?(' · '+body.transport):'';
      $('command').textContent=response.ok?'Comando: '+command+transport:'Erro: '+(body.error||'falha');
    }
    if(body.transport&&lastData){
      lastData.ptz_last_transport=body.transport;
      renderControl(lastData);
    }
    if(!response.ok&&response.status===401)authenticated=false;
    return response.ok?body:null;
  }catch(error){
    $('command').textContent='Erro: '+error.message;
    return null;
  }
}

async function holdPtz(direction,generation){
  let result=await sendPtz(direction);
  if(
    result
    && activeDirection===direction
    && generation===ptzHoldGeneration
  ){
    void ptzSnapshotLoop(direction,generation);
  }
  while(activeDirection===direction&&generation===ptzHoldGeneration&&result?.transport==='onvif'){
    await sleep(80);
    if(activeDirection!==direction||generation!==ptzHoldGeneration)break;
    result=await sendPtz(direction);
  }
}

function emergencyStop(){
  if(!activeDirection)return;
  activeDirection=null;
  ptzHoldGeneration++;
  if(lastData){
    setHealth(lastData);
    renderControl(lastData);
    enableControls(lastData);
  }
  void sendPtz('stop',true);
}

document.querySelectorAll('[data-snapshot-channel]').forEach(button=>{
  button.addEventListener('click',()=>loadSnapshotChannel(Number(button.dataset.snapshotChannel)));
});

document.querySelectorAll('[data-dir]').forEach(button=>{
  const direction=button.dataset.dir;
  button.addEventListener('pointerdown',event=>{
    event.preventDefault();
    activeDirection=direction;
    const generation=++ptzHoldGeneration;
    if(lastData){
      setHealth(lastData);
      renderControl(lastData);
      enableControls(lastData);
    }
    button.setPointerCapture?.(event.pointerId);
    void holdPtz(direction,generation);
  });
  const stop=()=>{
    if(activeDirection===direction){
      activeDirection=null;
      ptzHoldGeneration++;
      if(lastData){
        setHealth(lastData);
        renderControl(lastData);
        enableControls(lastData);
      }
      void stopPtzAndCaptureFinal();
    }
  };
  button.addEventListener('pointerup',stop);
  button.addEventListener('pointercancel',stop);
  button.addEventListener('lostpointercapture',stop);
});

$('stop').addEventListener('click',()=>{
  activeDirection=null;
  ptzHoldGeneration++;
  if(lastData){
    setHealth(lastData);
    renderControl(lastData);
    enableControls(lastData);
  }
  void stopPtzAndCaptureFinal();
});
$('refreshSnapshots').addEventListener('click',refreshSnapshots);

window.addEventListener('blur',emergencyStop);
document.addEventListener('visibilitychange',()=>{
  if(document.hidden)emergencyStop();
});
window.addEventListener('pagehide',()=>{
  emergencyStop();
  for(const url of Object.values(snapshotUrls))if(url)URL.revokeObjectURL(url);
});

void refreshStatus();
statusTimer=setInterval(()=>{if(!document.hidden)void refreshStatus()},STATUS_REFRESH_MS);

function stopVideo(message='Vídeo parado.'){
  const session=videoSession;
  if(!session)return;
  videoSession=null;
  session.controller.abort();
  const video=$('videoFeed'+session.channel);
  video.pause();
  video.removeAttribute('src');
  video.load();
  video.hidden=true;
  if(session.objectUrl)URL.revokeObjectURL(session.objectUrl);
  setFeedUi(session.channel,'idle',message);
  if(lastData){setHealth(lastData);renderControl(lastData);enableControls(lastData);}
}

function waitForMediaEvent(target,event,signal,start){
  return new Promise((resolve,reject)=>{
    const finish=error=>{
      target.removeEventListener(event,done);
      target.removeEventListener('error',failed);
      signal.removeEventListener('abort',aborted);
      if(error)reject(error);else resolve();
    };
    const done=()=>finish();
    const failed=()=>finish(new Error('O navegador não conseguiu reproduzir o substream.'));
    const aborted=()=>finish(new DOMException('Vídeo interrompido','AbortError'));
    target.addEventListener(event,done,{once:true});
    target.addEventListener('error',failed,{once:true});
    signal.addEventListener('abort',aborted,{once:true});
    if(signal.aborted){aborted();return;}
    try{start?.();}catch(error){finish(error);}
  });
}

async function startVideo(channel){
  if(videoSession?.channel===channel){stopVideo();return;}
  if(videoSession||!lastData?.online||!authenticated||manualSnapshotBusy||ptzSnapshotRequests)return;
  if(!window.MediaSource){
    setFeedUi(channel,'error','Este navegador não oferece vídeo H.264 por MediaSource. Use capturar frame.');
    return;
  }
  const session={channel,controller:new AbortController(),objectUrl:null};
  videoSession=session;
  const signal=session.controller.signal;
  const video=$('videoFeed'+channel);
  setFeedUi(channel,'loading','Abrindo o substream original, sem recompressão...');
  if(lastData){setHealth(lastData);renderControl(lastData);}
  try{
    const stream='ch'+String(channel).padStart(2,'0')+'_1';
    const response=await fetch(api('api/video/'+stream),{signal,cache:'no-store'});
    if(!response.ok)throw new Error((await response.json()).error||'Vídeo indisponível');
    const codec=response.headers.get('X-Video-Codec')||'';
    if(!/^avc1\.[0-9a-f]{6}$/i.test(codec))throw new Error('Substream H.264 não identificado.');
    const type='video/mp4; codecs="'+codec+'"';
    if(!MediaSource.isTypeSupported(type))throw new Error('Perfil H.264 não suportado neste navegador.');
    const source=new MediaSource();
    const opened=waitForMediaEvent(source,'sourceopen',signal);
    session.objectUrl=URL.createObjectURL(source);
    video.src=session.objectUrl;
    video.muted=true;
    video.hidden=false;
    $('snapshotFeed'+channel).hidden=true;
    $('feedEmpty'+channel).hidden=true;
    await opened;
    const buffer=source.addSourceBuffer(type);
    const reader=response.body.getReader();
    while(!signal.aborted){
      const {value,done}=await reader.read();
      if(done)break;
      if(video.currentTime>30&&buffer.buffered.length){
        await waitForMediaEvent(buffer,'updateend',signal,()=>buffer.remove(0,video.currentTime-15));
      }
      await waitForMediaEvent(buffer,'updateend',signal,()=>buffer.appendBuffer(value));
      if(video.buffered.length){
        const end=video.buffered.end(video.buffered.length-1);
        if(end-video.currentTime>3)video.currentTime=Math.max(0,end-1);
      }
      void video.play().catch(()=>{});
      $('feedBadge'+channel).textContent='Ao vivo';
      $('feedBadge'+channel).className='badge success';
      $('feedMessage'+channel).textContent='Substream original · resolução e FPS da câmera · sem áudio.';
    }
    if(videoSession===session)stopVideo('Transmissão encerrada. Inicie novamente para continuar.');
  }catch(error){
    if(videoSession===session)stopVideo('Vídeo indisponível: '+error.message+'. Use capturar frame.');
  }
}

document.querySelectorAll('[data-video-channel]').forEach(button=>{
  button.addEventListener('click',()=>void startVideo(Number(button.dataset.videoChannel)));
});
document.addEventListener('visibilitychange',()=>{if(document.hidden)stopVideo();});
document.querySelectorAll('[data-home]').forEach(button=>{
  button.addEventListener('click',async ()=>{
    if(homeBusy||!lastData)return;
    const action=button.dataset.home;
    if(action==='clear'&&!window.confirm('Remover a posição de referência da câmera?'))return;
    homeBusy=true;
    enableControls(lastData);
    $('homeError').textContent='';
    try{
      const response=await fetch(api('api/home/'+action),{
        method:'POST',headers:{'Content-Type':'application/json'},body:'{}'
      });
      const result=await response.json();
      if(!response.ok)throw new Error(result.error||'Falha ao acessar a câmera.');
      await refreshStatus();
    }catch(error){
      $('homeError').textContent=error.message;
    }finally{
      homeBusy=false;
      enableControls(lastData);
    }
  });
});
window.addEventListener('pagehide',()=>stopVideo());
