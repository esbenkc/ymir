  let demoHash='#general';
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
  $('#prev').onclick=()=>show(stepIndex-1);
  $('#next').onclick=()=>show((stepIndex+1)%frames.length);
  const reactions=new Map();
  async function kapi(path,opts) {
    const f=frames[stepIndex], get=i=>i==null?null:structuredClone(pool[i]);
    if(path.endsWith('/react')){
      const m=structuredClone(S.msgs.get(Number(path.split('/')[1])));
      const rx=(m.meta??={}).reactions??={}, key=opts.body.emoji;
      if(rx[key] && !opts.body.note)delete rx[key];else rx[key]={note:opts.body.note};
      m.rev=(m.rev||0)+1;reactions.set(m.id,rx);cue(1);return m;
    }
    if(path==='state')return {...structuredClone(f.state),agents:f.state.agents.map(get)};
    if(path.startsWith('children?')){
      const d=f.lists[new URLSearchParams(path.split('?')[1]).get('parent')];
      if(d)return {node:get(d.node),messages:d.messages.map(get).map(m=>{if(reactions.has(m.id))(m.meta??={}).reactions=reactions.get(m.id);return m}),path:d.path.map(get)};
    }
    if(path==='read'||path.startsWith('opened/'))return {};
    throw Object.assign(new Error('Demo'),{status:404});
  }
  function matchesNext(m,a){
    const id=frames[stepIndex+1]?.lists[m.id]?.node;
    return pool[id]?.meta?.chosen?.action_id===a.id;
  }
  async function show(n){
    const f=frames[n];
    if(!f)return;
    cue(f.scene===frames[stepIndex].scene?0:1);
    if(!n)reactions.clear();
    stepIndex=n;
    $('#chapter').textContent=f.scene+' · '+f.title;
    $('#tour').dataset.step=n+1;
    parent.postMessage({scene:f.scene},'*');
    schedule();
    $('#prev').disabled=!n;
    const end=n===frames.length-1;
    $('#next').textContent=end?'↻':'›';
    $('#next').setAttribute('aria-label',end?'Replay':'Next');
    S.lists.clear(); S.msgs.clear();
    applyState(await kapi('state'));
    await loadList('general');
    const last=Math.max(...Object.keys(f.lists).map(Number).filter(Number.isFinite));
    const root=pool[f.lists[last].node].parent_id || last;
    const hash=(S.channels.has(root)?'#c':'#t')+root;
    demoHash=hash;
    await loadList(String(root));
    await route();
    renderAll();
    requestAnimationFrame(()=>{for(const el of document.querySelectorAll('.feed')) el.scrollTop=el.scrollHeight});
  }
  let visible=false, timer, lastSound=-Infinity;
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  function silence(){tones.forEach(a=>a.pause())}
  function schedule(){
    clearTimeout(timer);
    if(!visible || document.hidden){silence();return}
    if(!reduce.matches && stepIndex+1<frames.length && !document.activeElement.matches('textarea,input') && $('#fallback').hidden)
      timer=setTimeout(()=>show(stepIndex+1),6500);
  }
  function selectScene(scene){
    const ids=frames.map((f,i)=>f.scene===scene?i:-1).filter(i=>i>=0);
    if(ids.length)show(reduce.matches?ids.at(-1):ids[0]);
  }
  addEventListener('message',e=>{
    if(e.source!==parent || !e.data)return;
    if(typeof e.data.visible==='boolean'){visible=e.data.visible;schedule()}
    if(e.data.jump){$('#fallback').hidden=true;selectScene(e.data.jump)}
  });
  document.addEventListener('visibilitychange',schedule);
  document.addEventListener('focusin',schedule);
  document.addEventListener('focusout',()=>setTimeout(schedule,0));
  reduce.addEventListener('change',()=>selectScene(frames[stepIndex].scene));
  $('#fallback button').onclick=()=>{$('#fallback').hidden=true;parent.postMessage({download:true},'*');schedule()};
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){$('#fallback').hidden=true;schedule()}});
