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
    if (!audible) return;
    const a=tones[n];
    a.volume=.32;
    a.currentTime=0;
    a.play().catch(()=>{ audible=false; soundState(); });
  }
  function soundState(){
    $('#sound').textContent=audible?'🔊':'🔇';
    $('#sound').setAttribute('aria-pressed',String(audible));
  }
  $('#sound').onclick=()=>{audible=!audible;soundState();cue(2)};
  $('#prev').onclick=()=>show(stepIndex-1);
  $('#next').onclick=()=>show((stepIndex+1)%frames.length);
  async function kapi(path,opts) {
    const f=frames[stepIndex], get=i=>i==null?null:structuredClone(pool[i]);
    if(path==='state')return {...structuredClone(f.state),agents:f.state.agents.map(get)};
    if(path.startsWith('children?')){
      const d=f.lists[new URLSearchParams(path.split('?')[1]).get('parent')];
      if(d)return {node:get(d.node),messages:d.messages.map(get),path:d.path.map(get)};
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
    stepIndex=n;
    $('#chapter').textContent=f.scene+' · '+f.title;
    $('#count').textContent=(n+1)+'/'+frames.length;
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
