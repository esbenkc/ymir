"""python web-demo/build.py existing-public new-stage"""
import sys, shutil, json, re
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
    if not m:return None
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
from base64 import b64encode
from html import escape
sounds={w.stem:'data:audio/wav;base64,'+b64encode(w.read_bytes()).decode() for w in here.glob('*.wav')}
js=js.replace("new Audio(name+'.wav')","new Audio("+json.dumps(sounds)+"[name])")
js=js.replace("if (location.hash === hash) route();","demoHash=hash; route();").replace("else location.hash = hash;","").replace('let hs = location.hash','let hs = demoHash')
js=js.replace('if (d.ymirWidget === "h")', 'if (d.ymirWidget === "tap") cue(1); else if (d.ymirWidget === "h")')
js=js.replace('if (text && m) widgetAsk(f, m, text);','if (text && m && [11,28].includes(stepIndex)) show(stepIndex+1);')
html=re.sub(r'<link [^>]+>','',html).replace("media-src 'self'","media-src data:").replace("script-src 'self'","script-src")
html=html.replace('</head>','<style>'+(app/'app.css').read_text()+(here/'player.css').read_text()+'</style></head>')
lib=(app/'lib.js').read_text()
lib=lib.replace('WIDGET_SHELL + s', """WIDGET_SHELL + `<script>addEventListener('click',()=>parent.postMessage({ymirWidget:'tap'},'*'))</script>` + s""")
lib=lib[:lib.index('    let d = null;',lib.index('function secretHtml'))]+"    return '';\n  }\n"+lib[lib.index('  function widgetHtml'):]
for name,body in [('lib',lib),('app',js)]:
    html=html.replace(f'<script src="static/{name}.js"></script>','<script>'+body.replace('</script',r'<\/script')+'</script>')
# Keep complete, readable inputs next to the stage for editorial review.
(out.parent/'juno-review.html').write_text(html)
(out.parent/'juno-scenes.json').write_text(json.dumps([s['title'] for s in story['scenes']]))
page=(out/'index.html').read_text()
i=page.index('<section class="scroller"')
j=page.index('<div class="steps"',i)
page=page[:i]+'''<section id="day" style="max-width:1160px;margin:32px auto 68px;padding:0 10px;scroll-margin-top:70px"><iframe title="Juno Runs a Game Studio" sandbox="allow-scripts" referrerpolicy="no-referrer" loading="lazy" srcdoc="'''+escape(html,quote=True)+'''"  style="display:block;width:100%;height:clamp(425px,69svh,745px);border:1px solid #cfcfc8;border-radius:16px;box-shadow:0 14px 40px #25251a14"></iframe></section>'''+page[j:]
page=page[:page.index('var game=$(".game")')]+ 'var sc=$("#day");\n'+page[page.index('var dock=$(".dock")'):]
(out/'index.html').write_text(page)
