"""python web-demo/build.py existing-public new-stage"""
import hashlib
import json
import re
import shutil
import sys
from html import escape
from pathlib import Path

src,out=map(Path,sys.argv[1:])
here=Path(__file__).parent
app=Path('ymir/static')
story=json.loads(Path('ymir/demo/story.json').read_text())
raw=Path('frames.json').read_text()
frames=json.loads(raw)
assert len(frames)==sum('pause' not in step for s in story['scenes'] for step in s['steps'])
assert all(step['secret'] not in raw for s in story['scenes'] for step in s['steps'] if 'secret' in step)
assert '/Users/' not in raw and '/tmp/' not in raw
# Store each unique version once. Rebuild lists from their original ordering.
pool={}
def ref(m):
    if not m:
        return None
    return pool.setdefault(json.dumps(m,separators=(',',':')),len(pool))
for frame in frames:
    for d in frame['lists'].values():
        d.update(node=ref(d['node']),path=list(map(ref,d['path'])),messages=list(map(ref,d['messages'])))
    frame['title']=story['scenes'][frame['scene']-1]['title']
    frame['state']['agents']=[ref(a) for a in frame['state']['agents']]
shutil.copytree(src,out)
data='const pool=['+','.join(pool)+'],frames='+json.dumps(frames,separators=(',',':'))+';'
js=(app/'app.js').read_text()
i=js.index('  async function kapi(')
j=js.index('  function locked()',i)
js=js[:i]+data+(here/'player.js').read_text()+js[j:]
js=js.replace('onclick: () => openAgent(a),','onclick: () => go(a.home_msg_id ? "#t"+a.home_msg_id : "#general"),')
js=js.replace('clickAction(m, a, box);','if (matchesNext(m,a)) show(stepIndex+1);').replace('disabled: chosen ? true : null','disabled: chosen || !matchesNext(m,a) ? true : null')
i=js.index('    poll();' ,js.index('async function boot()'))
js=js[:i]+'    await show(0);'+js[js.index('\n  }',i):]

html=(app/'index.html').read_text()
html=re.sub(r'<script>.*?</script>','',html,flags=re.S)
html=re.sub(r'<link rel="manifest".*?>','',html)
html=html.replace('<head>','''<head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self'; frame-src 'self' about:; connect-src 'none'; form-action 'none'; base-uri 'none'">''')
html=html.replace('</head>','<link rel="stylesheet" href="player.css"></head>').replace('<body>', '<body>'+(here/'controls.html').read_text())
assert 'id="tour"' in html

js=js.replace("if (location.hash === hash) route();","demoHash=hash; route();").replace("else location.hash = hash;","").replace('let hs = location.hash','let hs = demoHash')
js=js.replace('if (d.ymirWidget === "h")', 'if (d.ymirWidget === "tap") cue(1); else if (d.ymirWidget === "h")')
js=js.replace('if (text && m) widgetAsk(f, m, text);','if (text && m && [11,28].includes(stepIndex)) show(stepIndex+1);')
lib=(app/'lib.js').read_text()
lib=lib.replace('WIDGET_SHELL + s', """WIDGET_SHELL + `<script>addEventListener('click',()=>parent.postMessage({ymirWidget:'tap'},'*'))</script>` + s""")
lib=lib[:lib.index('    let d = null;',lib.index('function secretHtml'))]+"    return '';\n  }\n"+lib[lib.index('  function widgetHtml'):]
demo=out/'demo'
demo.mkdir()
js=js.replace('localStorage.', 'volatileStore.').replace('    await show(0);','    selectScene(1);')
js="const volatileStore={getItem:()=>null,setItem(){},removeItem(){}};\n"+js
js=js.replace('const p = m.preview;',"""const p = m.preview && {...m.preview,text:m.preview.text?.replaceAll('(widget)','').trim()};""")
js=js.replace('async send() {','''async send() {
      if(this.ta.value.trim()){
        this.ta.value=""; this.onInput(); cue(0);
        $("#fallback span").textContent='''+json.dumps(story['unscripted'])+''';
        $("#fallback").hidden=false; schedule();
      }
      return;
''').replace('this.ta.focus({ preventScroll: true });','')
html=re.sub('<link rel="(icon|apple-touch-icon)"[^>]*>','',html).replace('static/','')
for name,body in [('lib.js',lib),('app.js',js),('index.html',html)]:
    (demo/name).write_text(body)
for path in [app/'app.css',here/'player.css',*here.glob('*.wav')]:
    shutil.copy(path,demo)
host=(here/'host.html').read_text().replace('STEPS',''.join(f'<button data-jump="{i}">{escape(s["title"])}</button>' for i,s in enumerate(story['scenes'],1)))
page=(src/'index.html').read_text()
page=page[:page.index('<section class="scroller"')]+host+page[page.index('<div class="steps"'):]
page=page[:page.index('var game=$(".game")')]+ 'var sc=$("#day");\n'+page[page.index('var dock=$(".dock")'):]
(out/'index.html').write_text(page)


def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
manifest=json.loads((src.parent/'code-sources.json').read_text())
manifest['juno']={'source':'ymir/demo/story.json','sha256':sha(Path('ymir/demo/story.json')),'files':{str(p.relative_to(out)):sha(p) for p in sorted(demo.iterdir())},'homepage':sha(out/'index.html')}
(out.parent/'code-sources.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2))
