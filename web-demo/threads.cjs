const {chromium,devices}=require('playwright-core'),assert=require('node:assert/strict');
(async()=>{
const b=await chromium.launch({executablePath:process.env.CHROME});
try{await Promise.all([1280,390].map(async width=>{
 const p=await b.newPage(width===390?devices['iPhone 13']:{viewport:{width,height:800}});
 const base=process.argv[2];
 if(base)await p.route('**/*',r=>{
  const url=new URL(r.request().url()),path=base+url.pathname+(url.pathname.endsWith('/')?'index.html':'');
  return url.hostname==='localhost'&&require('fs').existsSync(path)?r.fulfill({path}):r.abort();
 });
 const js=p.waitForResponse(r=>r.url().endsWith('/demo/app.js'));
 await p.goto(base?'http://localhost/':'https://useymir.com/');
 const frame=p.locator('#day iframe');
 await frame.evaluate(e=>e.scrollIntoView({block:'center',behavior:'instant'}));
 const data=(await (await js).text()).split('const pool=')[1].split(';  let demoHash')[0];
 const pool=JSON.parse(data.split('],frames=')[0]+']'),frames=JSON.parse(data.split('],frames=')[1].split(';')[0]);
 const f=p.frameLocator('#day iframe');
 await f.locator('#tour[data-step]').waitFor();
 const seek=(seek,drag)=>frame.evaluate((e,d)=>e.contentWindow.postMessage(d,'*'),{seek,drag});
 let count=0;
 for(const x of frames){
  const ev=x.events.find(e=>e[2]===null && pool[x.lists[e[1]].node].author==='you' && !pool[x.lists[e[1]].node].parent_id);
  if(!ev)continue;
  const id=ev[1],reply=x.events.find(e=>e[1]>id);
  if(!reply)throw Error('no reply '+id);
  const root=f.locator('.feed:visible .msg[data-id="'+id+'"]:visible');
  const answer=f.locator('.feed:visible .msg[data-id="'+reply[1]+'"]:visible');
  for(const jump of [false,true]){
   await seek(jump?reply[0]:ev[0]-120,jump);
   await p.waitForTimeout(65);
   if(!jump){
    await root.last().waitFor({timeout:1500});
    assert.equal(await answer.count(),0);
   }
   await answer.first().waitFor({timeout:3000});
   const ids=await answer.first().evaluate(e=>Array.from(e.closest('.feed').querySelectorAll('.msg'),m=>Number(m.dataset.id)));
   assert.equal(ids[0],id,JSON.stringify({width,id,jump,ids}));
   assert.equal(ids.filter(i=>i===id).length,1);
   assert((await root.last().innerText()).includes(pool[x.lists[id].node].text.slice(0,20)));
   if(id===6 && jump){
    await seek(reply[0],true);await p.waitForTimeout(200);
    await p.screenshot({path:'scene3-'+width+'.png'});
   }
  }
  count++;
 }
 assert.equal(count,11);console.log(width,count);
}))}finally{await b.close()}
})();
