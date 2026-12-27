const {chromium,devices}=require('playwright-core'),assert=require('node:assert/strict');
(async()=>{
const b=await chromium.launch({executablePath:process.env.CHROME});
try{await Promise.all([1280,390,1440].map(async width=>{
const p=await b.newPage(width===390?devices['iPhone 13']:{viewport:{width,height:width===1280?800:900}});
p.setDefaultTimeout(4500);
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
const f=p.frameLocator("#day iframe"),step=n=>f.locator("#tour[data-step=\""+n+"\"]").waitFor();
const rail=p.locator('#scrub'),body=()=>f.locator('body').innerText();
await step(1);
assert(!(await body()).includes('What do players'));
await p.waitForTimeout(850);
const ta=f.locator('textarea:visible').last();
assert.match(await ta.inputValue(),/What do/);assert(!(await body()).includes('What do'));
assert(await ta.evaluate(t=>document.activeElement!==t));
assert(!(await body()).includes('our game?'));
await f.locator('#sound').click();
await f.locator('.lv-reply').last().waitFor({timeout:5000});
await f.getByText('Players love the dog.',{exact:true}).last().waitFor({timeout:3000});
await f.getByText(/412 reviews\./).last().waitFor({timeout:3000});
assert((await body()).includes('412 reviews.'));
assert((await f.locator('body').evaluate(()=>window.plays.length))>=2);
await step(2);
await rail.focus();await rail.press('Home');await p.waitForTimeout(150);
for(let i=0;i<4;i++){await rail.press('ArrowRight');await p.waitForTimeout(160)}
await step(9);
const action=f.locator('.m-acts button:enabled').last();
await action.waitFor({timeout:9000});
await p.waitForTimeout(2100);await step(9);
assert(await rail.evaluate(e=>getComputedStyle(e,'::after').borderRadius==='8px'));

await action.click();await step(10);
const r=await rail.boundingBox();
assert(r.height>=44);assert.equal(await rail.locator('i').count(),8);
await p.mouse.move(r.x+20,r.y+4);await p.mouse.down();await p.mouse.move(r.x+r.width*.96,r.y+4,{steps:8});
await rail.locator('span').waitFor();await p.mouse.up();await p.waitForTimeout(200);
assert.equal(await rail.getAttribute('aria-valuenow'),'96');
await rail.press('End');await step(34);
await rail.click();await step(1);
await p.emulateMedia({reducedMotion:'reduce'});
await rail.press('Home');await p.waitForTimeout(200);
assert((await body()).includes('412 reviews.'));
await rail.press('ArrowRight');await step(3);
await p.waitForTimeout(1200);await step(3);
assert.deepEqual(errors,[]);console.log(width,'OK');await p.close();
}))}finally{await b.close()}
})()
