"""Local, read-only historical conversations. Explicit forks only."""
from pathlib import Path
import json, sqlite3, hashlib, os, re
from datetime import datetime, timezone, timedelta
from .sessions import new_session, session_dir
from .chat import State

def connect(home):
    db=sqlite3.connect((home/'history.sqlite').resolve().as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    return db

PAGE_SIZE = 12000

def preview(db, key, page):
    # SQLite substr uses Unicode codepoints, so a page cannot split a surrogate pair.
    page = max(0, int(page))
    row = db.execute("select length(body) from docs where id=?", (key,)).fetchone()
    if not row:
        raise ValueError("未找到会话")
    pages = max(1, (row[0]+PAGE_SIZE-1)//PAGE_SIZE)
    page = min(page, pages-1)
    body = db.execute("select substr(body,?,?) from docs where id=?",
                      (page*PAGE_SIZE+1,PAGE_SIZE,key)).fetchone()[0]
    return dict(body=body,page=page,pages=pages,total=row[0])

def search(home, q):
    from contextlib import closing
    with closing(connect(home)) as db:
        if q.get("id") and "page" in q:
            return preview(db,q["id"],q["page"])
        if q.get("id"):
            r=db.execute("select title,source,body from docs where id=?",(q["id"],)).fetchone()
            if not r: raise ValueError("未找到会话")
            return dict(r)
        where=[]; args=[]
        text=q.get("q","").strip()[:120]
        if text:
            if len(text)>=3 and db.execute("select 1 from sqlite_master where name='idx'").fetchone():
                where.append('rowid in (select rowid from idx where idx match ?)')
                args.append('"'+text.replace('"','""')+'"')
            else:
                where.append("(instr(lower(title),lower(?)) or instr(lower(body),lower(?)))")
                args.extend([text,text])
        if q.get('day'):
            where.append('instr(days,?)')
            args.append(q['day'])
        if q.get("source"):
            where.append('source=?')
            args.append(q['source'])
        clause=" where "+" and ".join(where) if where else ""
        total=db.execute("select count(*) from docs"+clause,args).fetchone()[0]
        results=db.execute("select id,source,title,stamp,n from docs"+clause+" order by stamp desc,id limit 50 offset ?",
                           args+[max(0,int(q.get('offset',0)))])
        return dict(total=total,rows=[dict(r) for r in results])

def fork(app, body):
    cfg=app.cfg(body['project'])
    doc=search(app.home,dict(id=body["id"]))
    ov=dict(mode="chat",chat_default="none",members=[
        dict(name="gpt",cli="codex",can_edit=False),dict(name="gemini",cli="agy",can_edit=False),
        {'name': 'claude', 'cli': 'claude', 'model': '', 'can_edit': False, 'web_search': False, 'explicit_only': False}])
    sid=new_session(cfg,"基于历史会话继续讨论",overrides=ov,title="续聊 · "+doc["title"][:72])
    d=session_dir(cfg,sid)
    # No execution, no recovered CLI credentials or old tool calls.
    record=dict(id=1,role="history",kind="reference",text=doc["body"],ts=datetime.now().astimezone().isoformat(),
                source=body["id"])
    (d/"chat.jsonl").write_text(json.dumps(record,ensure_ascii=False)+"\n",encoding="utf8")
    state=State(d/"state.json")
    state.data.update(next_id=2,run=dict(task="",mode="chat",status="idle"))
    state.save()
    return {"id":sid}

def localday(stamp):
    try:
        return datetime.fromisoformat(stamp.replace("Z","+00:00")).astimezone().date().isoformat()
    except (ValueError,OverflowError):
        return stamp[:10]

def ingest(root,home):
    tmp=home/'history.new.sqlite'
    if tmp.exists():raise FileExistsError(tmp)
    db=sqlite3.connect(tmp)
    db.execute("create table docs(id text unique,source text,title text,stamp text,n int,body text,days text)")
    rows=json.loads((root/'all-index.json').read_bytes())
    for stamp,source,title,project,n,f in rows:
        if Path(f).name!=f:raise ValueError(f)
        content=(root/'Chats'/f).read_text(encoding='utf8')
        times=re.findall(r"^## (?:用户|Claude)\s+(\d{4}-\d\d-\d\dT[0-9:.+Z-]+)",content,re.M)
        days={localday(t) for t in times} or {localday(stamp)}
        db.execute("insert into docs values(?,?,?,?,?,?,?)",(Path(f).stem,source,title,max(times or [stamp]),n,content," ".join(sorted(days))))
    db.execute("create index newest on docs(stamp desc,id)")
    try:
        db.execute("create virtual table idx using fts5(title,body,content='docs',tokenize='trigram')")
        db.execute("insert into idx(idx) values('rebuild')")
    except sqlite3.OperationalError as e:
        if 'no such' not in str(e):raise
    db.commit()
    assert db.execute('pragma integrity_check').fetchone()[0]=='ok'
    print(db.execute("select source,count(*),sum(instr(days,'2026-12-18')>0) from docs group by source").fetchall(),flush=True)
    db.close()
    os.replace(tmp,home/'history.sqlite')
if __name__=='__main__':
    import sys
    ingest(Path(sys.argv[1]),Path(sys.argv[2]))

