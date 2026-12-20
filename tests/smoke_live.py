"""Opt-in: calls two signed-in CLI providers with synthetic data, in a blank workspace."""
import tempfile, time, subprocess, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agentchat.webui import App

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    ws=root/'empty'
    ws.mkdir()
    subprocess.run(['git','init','-q'],cwd=ws,check=True)
    (root/'config.toml').write_text('[workspace]\ndir="empty"\n[agents.gpt]\nkind="chat_ro"\ncli="codex"\n',encoding="utf8")
    app=App(root)
    app.data['projects']=[dict(id='p',config=str(root/'config.toml'),name="smoke")]
    opts=dict(mode="chat",chat_default="none",members=[dict(name="gemini",cli="agy",can_edit=False),dict(name="gpt",cli="codex",can_edit=False)])
    sid=app.create_session('p',dict(goal="@gemini 请只回复一个你选择的六位数字。@gpt 只重复 gemini 刚回复的同一个数字。两人均不得使用工具。",overrides=opts))['id']
    proc=app.procs[sid]
    proc.wait(timeout=120)
    d=app.session('p',sid,0)
    print('status',d['status'],'records',[(r['role'],r.get('ok')) for r in d['records']])
    if proc.returncode or len(d['records'])!=3 or not all(r.get("ok",True) for r in d['records']):
        print(d['log_tail'][-900:]);raise RuntimeError('dispatch')
    import re
    nums=[re.findall(r'\d{6}',r['text']) for r in d['records'][1:]]
    print('matched',bool(nums[0]) and nums[0]==nums[1])
    assert nums[0] and nums[0]==nums[1]

