const {chromium}=require('playwright-core');
(async()=>{
const b=await chromium.launch({executablePath:process.env.CHROME});
try{for(const width of [1280,390]){
const p=await b.newPage({viewport:{width,height:850},reducedMotion:width===390?'reduce':'no-preference'});
p.setDefaultTimeout(3000);
p.on('pageerror',e=>console.log('error',e.message.slice(0,120)));
p.on('console',e=>{if(e.type()==='error')console.log(e.text().slice(0,100))});
await p.addInitScript(()=>{window.plays=0;document.addEventListener('playing',()=>window.plays++,true);const play=Audio.prototype.play;Audio.prototype.play=async function(){await play.call(this);window.plays++}});
await p.goto('http://127.0.0.1:18832/');
await p.locator('#day').evaluate(e=>e.scrollIntoView({block:'center',behavior:'instant'}));
const f=p.frameLocator('#day iframe');await f.locator('#count').getByText('1/34',{exact:true}).waitFor();
const plays=()=>f.locator('#tour').evaluate(()=>window.plays);
if(await plays()) throw Error('autoplay');
await f.locator('#sound').click();
for(let n=1;n<=34;n++){
await f.locator('#count').getByText(n+'/34',{exact:true}).waitFor();
await p.waitForTimeout(100);
if([1,9,29,34].includes(n)){
console.log(width,n,await f.locator('#app').evaluate(e=>[e.innerText.length,window.plays,e.scrollWidth,e.clientWidth]));
await p.screenshot({path:"proof"+width+'-'+n+'.png'})}
if(n===29){
 const before=await plays();
 const dog=f.frameLocator('iframe.wg-f').last().getByText('Pet Biscuit',{exact:true});
 await dog.click();await p.waitForTimeout(250);
 if(await plays()<=before)throw Error('pet audio');
}
if(n===9 || n===32)await f.locator('.m-acts button:enabled').last().click();
else await f.locator('#next').click();
}
await f.locator('#count').getByText('1/34',{exact:true}).waitFor();
if(await plays()<35) throw Error('audio');
if(width===390)await f.locator('#pane-back').click();
await f.locator('[data-nav=general]').evaluate(a=>a.click());
await f.locator('#feed .m-rep').first().click();
console.log('replay/thread OK',width,await plays());
await p.close()
}}finally{await b.close()}
})()
