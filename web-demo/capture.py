"""Run from repo root via python -m web-demo.capture, in a fresh mock office."""
import json
import os
from pathlib import Path

from ymir import demo

original = demo.Player.step
frames = []
def capture(self, step):
    original(self, step)
    if 'pause' in step:
        return
    with self.db() as c:
        ids = [str(r[0]) for r in c.execute('select id from messages where deleted=0')]
    lists = {k:self.api('children?parent='+k+'&limit=100') for k in ['general',*ids]}
    frames.append(dict(state=self.api('state'), lists=lists))
    print('frame',len(frames),flush=True)

def play(self,*args,**kwargs):
    for scene in self.story['scenes']:
        for step in scene['steps']:
            capture(self,step)
            if 'pause' not in step:
                frames[-1]['scene']=scene['n']
    with Path('frames.json').open('x') as out:
        json.dump(frames,out)
    os._exit(0)

assert not Path('frames.json').exists()
demo.Player.play=play
demo.main(['--seed','--no-open'])
