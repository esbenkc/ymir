"""python -m web-demo.build existing-public new-stage"""
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

from ymir.stream import partial_reply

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
# Mirror demo.main, Script and llm.mock. Keep only offsets into the captured messages.
clock = 1500
seen = 0
pending = iter(frames)
frame = None
for scene in story['scenes']:
    for action in scene['steps']:
        if 'pause' in action:
            clock += action['pause'] * 1000
            frame['end'] = clock
            continue
        frame = next(pending)
        frame['events'] = []
        for mid in range(seen+1, len(frame['lists'])):
            msg = frame['lists'][str(mid)]['node']
            body = msg['text']
            events = frame['events']
            if msg['author'] == 'you':
                # Mac posts atomically. Reveal the question during the lead-in.
                start = 500 if mid == 1 else clock
                clock = 1500 if mid == 1 else clock + 960
                for i in range(8):
                    events.append([start+(clock-start)*i/8, mid, max(1,len(body)*(i+1)//8), []])
            else:
                turn = next(t for t in story['turns'] if t['reply'].get('reply','')[:50] == body[:50])
                live = turn.get('live', [])
                for j in range(len(live)):
                    events.append([clock, mid, 0, live[:j+1]])
                    clock += turn.get('delay_s', .6)*1000
                words = json.dumps(turn['reply'], ensure_ascii=False).split(' ')
                stride = max(1,len(words)//6)
                for j in range(stride,len(words),stride):
                    length = len(partial_reply(' '.join(words[:j])))
                    events.append([clock, mid, min(length,len(body)), live])
                    clock += 120
            events.append([clock, mid, None, []])
            if msg['author'] == 'you' and msg['parent_id'] is None:
                clock += 350  # Show the sent request before the first reply starts.
            seen = mid
        clock += 250
        frame['end'] = clock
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
# Keep the original request in the feed when a thread becomes a channel.
assert js.count('renderFeed(feed, String(v.id), { where: "main" });') == 1
js=js.replace('renderFeed(feed, String(v.id), { where: "main" });',
              'renderFeed(feed, String(v.id), { where: "main", head: root?.author === "you" ? v.id : null });')
assert js.count('root ? excerpt(root, 140) : ""') == 1
js=js.replace('root ? excerpt(root, 140) : ""',
              'root && root.author !== "you" ? excerpt(root, 140) : ""')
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
        $("#fallback").dataset.origin=this.ta.closest(".compose-w").id;
        $("#fallback").hidden=false; schedule();
      }
      return;
''').replace('this.ta.focus({ preventScroll: true });','')
html=re.sub('<link rel="(icon|apple-touch-icon)"[^>]*>','',html).replace('static/','')
for name,body in [('lib.js',lib),('app.js',js),('index.html',html)]:
    (demo/name).write_text(body)
for path in [app/'app.css',here/'player.css',*here.glob('*.wav')]:
    shutil.copy(path,demo)
host=(here/'host.html').read_text()
page=(src/'index.html').read_text()
page=page[:page.index('<section class="scroller"')]+host+page[page.index('<div class="steps"'):]
page=page[:page.index('var game=$(".game")')]+ 'var sc=$("#day");\n'+page[page.index('var dock=$(".dock")'):]
def mac_guide(match):
    group = match[0]
    steps = re.findall('<p class="step">.*?</p>', group)
    if not steps:
        return group
    assert len(steps) == 4
    group = re.sub('<span class="no".*?</span>', '', group)
    group = re.sub('</div><div class="n" style="--i:[123]"><button.*?</button>', '', group)
    group = re.sub('<p class="step">.*?</p>', '', group)
    items = ''.join(steps).replace('<p ', '<li ').replace('</p>', '</li>')
    return group.replace('</p>', '</p><ol class="guide">'+items+'</ol>', 1)


page = re.sub(r'@media\(max-height:820px\) and \(min-width:1000px\)\{html.js .steps.*?\n', '', page)
page = page.replace('from=a||null;steps.scrollTop=0;', 'from=a||null;steps.scrollTop=0;$(".n",$("#"+k)).scrollTop=0;')
page = re.sub('<section class="grp" id="mac_.*?</section>', mac_guide, page)
page = re.sub(r'https://github\.com/esbenkc/ymir/releases/download/v[\d.]+/Ymir-[\d.]+-'
              r'(mac-arm64\.dmg|mac-x64\.dmg|win-x64\.exe)',
              r'https://github.com/esbenkc/ymir/releases/latest/download/Ymir-\1', page)
(out/'index.html').write_text(page)


def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
manifest=json.loads((src.parent/'code-sources.json').read_text())
manifest['juno']={'source':'ymir/demo/story.json','sha256':sha(Path('ymir/demo/story.json')),'files':{str(p.relative_to(out)):sha(p) for p in sorted(demo.iterdir())},'homepage':sha(out/'index.html')}
(out.parent/'code-sources.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2))
