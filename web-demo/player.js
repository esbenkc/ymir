  let demoHash='#general';
  // Follow the live step until the visitor moves on their own. The demo keeps playing.
  let follow=true, lastInput=-Infinity;
  for(const ev of ['pointerdown','keydown'])document.addEventListener(ev,e=>{if(e.isTrusted && !e.target.closest('#tour'))lastInput=performance.now()},true);
  function leaveLive(){if(performance.now()-lastInput<1500 && follow){follow=false;$('#live').hidden=false}}
  function backToLive(){follow=true;$('#live').hidden=true}
  document.addEventListener('click',e=>{
    const a=e.target.closest('a[href]');
    if(!a)return;
    e.preventDefault();
    if(a.getAttribute('href').startsWith('#'))go(a.getAttribute('href'));
  },true);
  let stepIndex = 0, audible = false;
  const tones = ['click1','rollover2','switch3'].map(name => new Audio(name+'.wav'));
  function cue(n) {
    if (!audible || !visible || document.hidden || performance.now()-lastSound<300) return;
    lastSound=performance.now();
    const a=tones[n];
    a.volume=.18;
    a.currentTime=0;
    a.play().catch(()=>{ audible=false; soundState(); });
  }
  function soundState(){

    $('#sound').setAttribute('aria-pressed',String(audible));
  }
  $('#sound').onclick=()=>{audible=!audible;soundState();if(audible)cue(2);else silence()};
  const reactions=new Map();
  async function kapi(path,opts) {
    const f=frames[stepIndex], get=i=>i==null?null:project(structuredClone(pool[i]));
    if(path.endsWith('/react')){
      const m=structuredClone(S.msgs.get(Number(path.split('/')[1])));
      const rx=(m.meta??={}).reactions??={}, key=opts.body.emoji;
      if(rx[key] && !opts.body.note)delete rx[key];else rx[key]={note:opts.body.note};
      m.rev=(m.rev||0)+1;reactions.set(m.id,rx);cue(1);return m;
    }
    if(path==='state')return {...structuredClone(f.state),unread:{},recent:[],focus:(f.state.focus||[]).filter(x=>x.id<limit),channels:f.state.channels.filter(c=>c.msg_id<=limit),agents:f.state.agents.map(i=>structuredClone(pool[i]))};
    if(path.startsWith('children?')){
      const d=f.lists[new URLSearchParams(path.split('?')[1]).get('parent')];
      if(d)return {node:get(d.node),messages:d.messages.map(get).filter(Boolean).map(m=>{if(reactions.has(m.id))(m.meta??={}).reactions=reactions.get(m.id);return m}),path:d.path.map(get)};
    }
    if(path==='read'||path.startsWith('opened/'))return {};
    throw Object.assign(new Error('Demo'),{status:404});
  }
  function matchesNext(m,a){
    const id=frames[stepIndex+1]?.lists[m.id]?.node;
    return pool[id]?.meta?.chosen?.action_id===a.id;
  }
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  const duration=frames.at(-1).end;
  const start=i=>frames[i-1]?.end||0;
  const chapters=frames.flatMap((f,i)=>frames[i-1]?.scene===f.scene?[]:[{title:f.title,start:start(i)}]);
  const choice=frames[8].events.at(-1)[0];
  let visible=false, lastSound=-Infinity, position=0, dragging=false, lastTick=0, animation;
  let event=null, limit=0;
  function silence(){tones.forEach(a=>a.pause())}
  function project(m){
    if(!m)return m;
    if(m.id>limit)return null;
    if(m.id===limit)m.rev=1000000+(event?.[0]||0);
    if(event && m.id===event[1] && event[2]!=null){
      const reply=m.text.slice(0,event[2]);
      m.actions=[];m.attachments=[];
      {
        m.text='';m.status='working';
        m.meta={live:{reply,steps:event[3].map((label,i)=>({label,done:!!reply||i<event[3].length-1}))}};
      }
    }
    if(limit<Object.keys(frames[stepIndex].lists).length-1 || event?.[2]!=null){
      m.preview=null;
      m.reply_count=frames[stepIndex].lists[m.id].messages.filter(i=>pool[i].id<=limit).length;
      if(!m.reply_count)m.repliers=[];
    }
    return m;
  }
  let simulated;
  function compose(text){
    if(simulated){
      const {ta,value}=simulated;
      if(ta.value===value)ta.value='';
      simulated=null;
    }
    const ta=[...document.querySelectorAll('#pane-compose textarea,#main-compose textarea')].find(t=>t.offsetWidth);
    if(!ta || !text || ta.value || ta===document.activeElement)return;
    ta.value=text;
    simulated={ta,value:text};
    ta.scrollTop=ta.scrollHeight;
  }
  async function renderFrame(n,draft){
    const f=frames[n];
    stepIndex=n;
    $('#chapter').textContent=f.scene+' · '+f.title;
    $('#tour').dataset.step=n+1;
    S.lists.clear(); S.msgs.clear(); S.work.clear();
    applyState(await kapi('state'));
    await loadList('general');
    if(!follow){
      const id=demoHash.match(/^#[ct](\d+)$/)?.[1];
      if(id)try{await loadList(id)}catch{}
    }else if(limit){
      const root=pool[f.lists[limit].node].parent_id || limit;
      demoHash=(S.channels.has(root)?'#c':'#t')+root;
      await loadList(String(root));
    }else demoHash='#general';
    const side=!follow && document.body.classList.contains('side-open');
    await route();
    if(side)document.body.classList.add('side-open');
    renderAll();
    compose(follow?draft:'');
    if(follow)requestAnimationFrame(()=>{for(const el of document.querySelectorAll('.feed')) el.scrollTop=el.scrollHeight});
  }
  function paint(t,force=false){
    position=Math.max(0,Math.min(duration,t));
    const n=position===duration?frames.length-1:frames.findIndex(f=>position<f.end);
    const next=frames[n].events.findLast(e=>e[0]<=position);
    const id=next?.[1]??(Object.keys(frames[n-1]?.lists||{}).length-1);
    parent.postMessage({position,duration,scene:frames[n].scene},'*');
    if(!force && n===stepIndex && next===event)return;
    const msg=next && pool[frames[n].lists[id].node];
    const typing=msg?.author==='you' && next[2]!=null;
    const shown=Math.max(0,typing?id-1:id);
    if(!force && msg && shown>limit)cue(typing||msg.author==='you'?0:1);
    event=next;limit=shown;
    renderFrame(n,typing?msg.text.slice(0,next[2]):'');
  }
  function tick(now){
    if(lastTick)paint(Math.min(position<choice?choice:duration,position+now-lastTick));
    lastTick=now;
    if(position!==choice && position<duration)animation=requestAnimationFrame(tick);
  }
  let hinted=false;
  function clearHint(){hinted=true;$('#hint').hidden=true}
  for(const event of ['pointerdown','keydown','input'])document.addEventListener(event,clearHint,true);
  function placeNotes(){
    const card=$('#fallback'),hint=$('#hint');
    if(card.hidden && hint.hidden)return;
    if(!card.hidden)clearHint();
    const pane=$('#pane-feed').offsetWidth>0;
    const origin=document.getElementById(card.dataset.origin);
    const box=origin?.offsetWidth?origin.querySelector('.cbox'):$(pane?'#pane-compose .cbox':'#main-compose .cbox');
    if(!box)return;
    const field=box.getBoundingClientRect();
    const feed=$(pane?'#pane-feed':'#feed').getBoundingClientRect();
    Object.assign(card.style,{left:field.left+'px',width:field.width+'px',bottom:(innerHeight-field.top+8)+'px'});
    Object.assign(hint.style,{left:(feed.left+feed.width/2)+'px',top:(feed.top+8)+'px',maxWidth:(feed.width-16)+'px'});
  }
  const layout=new ResizeObserver(placeNotes);
  for(const id of ['#feed','#pane-feed','#main-compose','#pane-compose'])layout.observe($(id));
  window.addEventListener('resize',placeNotes);
  function schedule(){
    if(visible && !document.hidden && !hinted){
      hinted=true;
      $('#hint').hidden=false;
      setTimeout(clearHint,6000);
    }
    placeNotes();
    cancelAnimationFrame(animation);lastTick=0;
    if(!visible || document.hidden){silence();return}
    if(!dragging && !reduce.matches && position!==choice && position<duration &&
       !document.activeElement.matches('textarea,input') && $('#fallback').hidden)
      animation=requestAnimationFrame(tick);
  }
  function seek(t){
    backToLive();
    $('#fallback').hidden=true;
    if(!t)reactions.clear();
    if(reduce.matches && t<duration){
      const scene=chapters.findLastIndex(c=>c.start<=t)+1;
      t=scene===5?choice:(chapters[scene]?.start??duration)-.01;
    }
    paint(t,true);schedule();
  }
  function show(n){
    if(frames[n])seek(reduce.matches?frames[n].end-.01:start(n));
    if(reduce.matches && n===9)paint(frames[n].end-.01,true);
  }
  function selectScene(scene){
    parent.postMessage({chapters,duration},'*');
    seek(chapters[scene-1].start);
  }
  addEventListener('message',e=>{
    if(e.source!==parent || !e.data)return;
    if(typeof e.data.visible==='boolean' && visible!==e.data.visible){visible=e.data.visible;schedule()}
    if(typeof e.data.drag==='boolean'){dragging=e.data.drag;schedule()}
    if(Number.isFinite(e.data.seek))seek(e.data.seek);
  });
  document.addEventListener('visibilitychange',schedule);
  document.addEventListener('focusin',schedule);
  document.addEventListener('focusout',()=>setTimeout(schedule,0));
  reduce.addEventListener('change',()=>selectScene(frames[stepIndex].scene));
  $('#burger')?.addEventListener('click',leaveLive);
  $('#live').onclick=()=>{backToLive();paint(position,true)};
  $('#dismiss').onclick=()=>{document.activeElement.blur();$('#fallback').hidden=true;schedule()};
  $('#fallback button').onclick=()=>{$('#fallback').hidden=true;parent.postMessage({download:true},'*');schedule()};
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){$('#fallback').hidden=true;schedule()}});
