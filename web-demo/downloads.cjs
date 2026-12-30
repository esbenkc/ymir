const {chromium,devices}=require('playwright-core'),assert=require('node:assert/strict');
(async()=>{
const b=await chromium.launch({executablePath:process.env.CHROME});
try{await Promise.all([1280,390].map(async width=>{
const p=await b.newPage(width===390?{viewport:{width,height:844},hasTouch:true,userAgent:"Mozilla/5.0 (Windows NT 10.0) Chrome/130"}:{viewport:{width,height:width===1280?800:900}});
p.setDefaultTimeout(4500);
const errors=[];
p.on('pageerror',e=>errors.push(e.message));
p.on('console',e=>{if(e.type()==='error')console.log(e.text().slice(0,95))});
const live=process.argv[2]==='live';
if(!live) await p.route('**/*',r=>{
 const url=new URL(r.request().url());
 if(url.hostname!=='localhost')return r.abort();
 const path=process.argv[2]+url.pathname+(url.pathname.endsWith('/')?'index.html':'');
 return require('fs').existsSync(path)?r.fulfill({path}):r.abort()
});
await p.addInitScript(()=>{window.plays=[];const play=Audio.prototype.play;Audio.prototype.play=async function(){await play.call(this);window.plays.push(performance.now())}});
await p.goto(live?'https://useymir.com/':'http://localhost/');
{
for(const [key,file] of Object.entries({mac_arm:'mac-arm64.dmg',mac_intel:'mac-x64.dmg',win:'win-x64.exe'})){
 const expected='https://github.com/esbenkc/ymir/releases/latest/download/Ymir-'+file;
 assert.equal(await p.locator('.pl[data-dl='+key+']').getAttribute('href'),expected);
}
assert.equal(await p.locator('a[href*="/ymir/releases/download/"]').count(),0);
await p.waitForTimeout(650);
await p.screenshot({path:'proof-buttons'+width+'.png'});

for(const k of ['linux','mac_arm','win','mac_intel']){
const a=p.locator('.pl[data-dl='+k+']');await a.evaluate(a=>a.addEventListener('click',e=>e.preventDefault(),{once:true}));if(width===390)await a.tap();else{await a.hover();await a.click()}
await p.waitForTimeout(650);
assert.equal(await p.locator('#'+k+' .n').first().evaluate(x=>getComputedStyle(x).backgroundColor),'rgb(29, 29, 31)');
await p.screenshot({path:'proof-'+width+k+'.png'});
if(k.startsWith('mac')){
assert.equal(await p.locator('#steps').getAttribute('data-show'),k);
const file=new URL(await a.evaluate(a=>a.href)).pathname.split('/').pop();
assert(file.endsWith(k==='mac_intel'?'-mac-x64.dmg':'-mac-arm64.dmg'));
assert(await p.locator('#'+k).isVisible());
console.log(width,k,file);
const panel=p.locator('#'+k+' .n');
for(const [css,count] of [['.step',4],['.x',1],['.done',1],['.no',0]])assert.equal(await panel.locator(css).count(),count);
const box=await panel.boundingBox();console.log(width,k,box);assert(box.y+box.height<=p.viewportSize().height);
assert.equal(await p.locator('#steps').evaluate(e=>getComputedStyle(e).maskImage),'none');
await p.setViewportSize({width,height:450});
assert(await panel.evaluate(e=>e.scrollHeight>e.clientHeight));
await panel.locator('.done').click();
await p.setViewportSize({width,height:width===390?844:800});
}else await p.keyboard.press('Escape');
assert(!await p.locator('#steps').isVisible());
}}
}))}finally{await b.close()}})()