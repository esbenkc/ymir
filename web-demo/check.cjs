const {chromium,devices}=require('playwright-core'),assert=require('node:assert/strict');
(async()=>{
const b=await chromium.launch({executablePath:process.env.CHROME});
try{for(const width of [1280,390,1440]){
const p=await b.newPage(width===390?devices['iPhone 13']:{viewport:{width,height:width===1280?800:900}});
p.setDefaultTimeout(2400);
const errors=[];
p.on('pageerror',e=>errors.push(e.message));
p.on('console',e=>{if(e.type()==='error')console.log(e.text().slice(0,95))});
await p.route('**/*',r=>{
 const url=new URL(r.request().url());
 if(url.hostname!=='localhost')return r.abort();
 const path=process.argv[2]+url.pathname+(url.pathname.endsWith('/')?'index.html':'');
 return require('fs').existsSync(path)?r.fulfill({path}):r.abort()
});
await p.addInitScript(()=>{window.plays=[];const play=Audio.prototype.play;Audio.prototype.play=async function(){await play.call(this);window.plays.push(performance.now())}});
await p.goto('http://localhost/');
const frame=p.locator('#day iframe'),center=()=>frame.evaluate(e=>e.scrollIntoView({block:'center',behavior:'instant'}));
await center();
const f=p.frameLocator('#day iframe'),step=n=>f.locator('#tour[data-step="'+n+'"]').waitFor();
await p.waitForTimeout(500);
console.log(width,errors,await frame.boundingBox(),await f.locator('#tour').getAttribute('data-step'));
await step(1);
assert(!await p.locator('.dock').isVisible());
assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
assert(await f.locator('#app').evaluate(el=>el.scrollWidth<=innerWidth&&!document.activeElement.matches('textarea')));
const plays=()=>f.locator('#tour').evaluate(()=>window.plays);
assert.equal((await plays()).length,0);
await f.locator('#sound').click();
if(width===1440){
 await p.screenshot({path:'review1440.png'});
 await p.waitForTimeout(6800);await step(2);
 await p.evaluate(()=>scrollTo({top:document.body.scrollHeight,behavior:'instant'}));
 await p.waitForTimeout(6800);await step(2);await center();
 await p.waitForTimeout(6800);await step(3);
 await p.emulateMedia({reducedMotion:'reduce'});
 await p.locator('#chapters button').nth(4).click();await step(10);
 await p.waitForTimeout(6800);await step(10);
}else{
for(let n=1;n<=34;n++){
 await step(n);await p.waitForTimeout(90);
 if(n===29||n===9)await p.screenshot({path:'review'+width+'-'+n+'.png'});
 if(n===29){await p.waitForTimeout(350);const prev=await plays();await f.frameLocator('iframe.wg-f').last().getByText('Pet Biscuit',{exact:true}).click();await p.waitForTimeout(180);assert((await plays()).length>prev.length)}
 if(n===9||n===32)await f.locator('.m-acts button:enabled').last().click();
 else await f.locator('#next').click();
}
await step(1);
await p.locator('#chapters button').nth(4).click();await step(9);
await f.locator('.m-rx .rx').last().evaluate(e=>e.click());
await f.locator('.m-rx .rx.on').last().waitFor({state:'attached'});
await f.locator('textarea:visible').last().fill('test');
await f.locator('.c-send:visible').last().click();
await f.locator('#fallback:visible').waitFor();
}
console.log(width,errors,(await plays()).length);assert.deepEqual(errors,[]);assert((await plays()).length>1);await p.close()
}}finally{await b.close()}
})()
