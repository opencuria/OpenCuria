"""Trusted runner-side snapshot program. Not agent instructions or shell input.

Only durable Codex thread state is portable; generated config, credentials,
logs, shell snapshots and plugin/skill caches are never exported. SQLite backup
is performed only after confirmed process/lease shutdown, including its WAL.
"""

from __future__ import annotations

MAX_STATE_BYTES = 50 * 1024 * 1024
MAX_SNAPSHOT = 68 * 1024 * 1024
SNAPSHOT_CHUNK_SIZE = 4 * 1024 * 1024
MAX_SNAPSHOT_CHUNKS = (MAX_SNAPSHOT + SNAPSHOT_CHUNK_SIZE - 1) // SNAPSHOT_CHUNK_SIZE
MAX_STATE_FILES = 256

# Kept standalone so the exact reviewed program can run with python3 -I -c.
STATE_PROGRAM = (
    f"""\
MAX={MAX_STATE_BYTES}
MAX_ENCODED={MAX_SNAPSHOT}
CHUNK_SIZE={SNAPSHOT_CHUNK_SIZE}
MAX_CHUNKS={MAX_SNAPSHOT_CHUNKS}
MAX_FILES={MAX_STATE_FILES}
"""
    r"""
import base64,hashlib,json,os,pathlib,re,shutil,sqlite3,stat,sys,tempfile
root=pathlib.Path(sys.argv[2])
pattern=r'/workspace/\.opencuria/harness/codex/[0-9a-f-]{36}/config'
assert re.fullmatch(pattern,str(root))
DB=re.compile(r'(?:state|thread_history|queue|goals|memories(?:_v2)?)_\d+\.sqlite')
def dirs(p):
    cur=pathlib.Path('/')
    for part in p.parts[1:]:
        cur=cur/part
        if not (cur.exists() or cur.is_symlink()):
            # Another chat may create it at the same time.
            try: cur.mkdir(mode=0o700)
            except FileExistsError: pass
        assert stat.S_ISDIR(cur.lstat().st_mode)
def regular(p,limit=MAX):
    s=p.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=limit
    return s
def valid(name):
    if DB.fullmatch(name): return True
    memory=r'(?:memories|memories_v2)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.md'
    if re.fullmatch(memory,name): return True
    pattern=(r'(?:sessions|archived_sessions)/\d{4}/\d{2}/\d{2}/'
             r'rollout-[A-Za-z0-9T_.:-]+\.jsonl')
    return bool(re.fullmatch(pattern,name))
def read(p,limit=MAX):
    regular(p,limit)
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        s=os.fstat(fd);assert s.st_nlink==1 and s.st_size<=limit
        with os.fdopen(fd,'rb',closefd=False) as f: data=f.read(limit+1)
        assert len(data)<=limit
        return data
    finally: os.close(fd)
def state_files():
    dirs(root)
    paths=list(root.iterdir())
    for subtree in ('sessions','archived_sessions','memories','memories_v2'):
        base=root/subtree
        if base.exists():
            dirs(base)
            for directory,children,names in os.walk(base,followlinks=False):
                assert len(paths)+len(children)+len(names)<=4096
                for name in children:
                    assert not (pathlib.Path(directory)/name).is_symlink()
                paths.extend(pathlib.Path(directory)/name for name in names)
    for p in sorted(paths):
        name=str(p.relative_to(root))
        if p.is_symlink(): raise ValueError('Symlink in managed Codex state')
        if valid(name): yield name,p
def keep_skills(source,target):
    kept=source/'skills'
    if kept.is_dir() and not kept.is_symlink() and not (target/'skills').exists():
        os.rename(kept,target/'skills')
def hold_marker():
    assert re.fullmatch(r'[1-9]\d{0,8}',sys.argv[3])
    return root/('hold-'+sys.argv[3])
def spoken(payload):
    output=payload.get('output')
    if isinstance(output,list):
        output=next((x.get('text') for x in output if isinstance(x,dict)),'')
    return output if isinstance(output,str) else ''
def open_calls(rollout):
    # A script that takes long goes on in the background; its number tells which.
    # The usage of a response is recorded at once, the total only after its calls.
    calls={};scripts={};done=[];used=[]
    lines=rollout.split(b'\n')
    for index,line in enumerate(lines[:-1]):
        if not (b'"call_id"' in line or b'"item_completed"' in line
                or b'"task_started"' in line or b'"token_' in line): continue
        row=json.loads(line);payload=row['payload']
        kind=payload.get('type') or row['type']
        if kind=='task_started': calls={};scripts={};done=[];used=[]
        elif kind=='token_count': used=[]
        elif kind=='token_usage_record': used.append(payload['usage'])
        elif kind=='item_completed': done.append((index,payload['item'].get('id')))
        elif kind in ('function_call','custom_tool_call'):
            arguments=payload.get('arguments') or '{}'
            script=''
            if payload['name']=='wait':
                try: script=str(json.loads(arguments).get('cell_id',''))
                except (ValueError,AttributeError): pass
            calls[payload['call_id']]=(payload['name'],index,script)
        elif kind in ('function_call_output','custom_tool_call_output'):
            name,began,script=calls.pop(payload['call_id'],('',index,''))
            going=re.search(r'^Script running with cell ID (\S+)',spoken(payload))
            if name=='wait' and not going: scripts.pop(script,None)
            elif going and name in ('exec','wait'):
                scripts.setdefault(going.group(1),began)
    began=[*scripts.values(),*(at for name,at,_ in calls.values() if name=='exec')]
    first=min(began,default=len(lines))
    return {'calls':{key:call[0] for key,call in calls.items()},
            'scripts':len(began),'carried_out':[key for at,key in done if at>first],
            'unreported':used}
dirs(root.parent)
os.umask(0o077)
action=sys.argv[1]
if action=='prepare':
    # Remove any upload target first; never open a workspace-created hardlink.
    target=root.parent/'restore.json'
    if target.exists() or target.is_symlink(): target.unlink()
    for target in root.parent.glob('restore-*.part'):
        assert re.fullmatch(r'restore-\d+\.part',target.name)
        target.unlink()
    # What a worker that died in the middle left behind.
    for target in (*root.parent.glob('.restore-*'),*root.parent.glob('.snapshot-*')):
        if target.is_dir() and not target.is_symlink(): shutil.rmtree(target)
        else: target.unlink()
elif action=='assemble':
    count=int(sys.argv[3]);digest=sys.argv[4]
    assert 1<=count<=MAX_CHUNKS and re.fullmatch(r'[a-f0-9]{64}',digest)
    target=root.parent/'restore.json'
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    hasher=hashlib.sha256();total=0
    try:
        with os.fdopen(fd,'wb') as output:
            for index in range(count):
                part=root.parent/('restore-'+str(index)+'.part')
                data=read(part,CHUNK_SIZE);total+=len(data)
                assert total<=MAX_ENCODED
                hasher.update(data);output.write(data);part.unlink()
            output.flush();os.fsync(output.fileno())
        assert hasher.hexdigest()==digest
    except BaseException:
        target.unlink();raise
elif action=='restore':
    record=json.loads(read(root.parent/'restore.json',MAX_ENCODED))
    assert record['home']==str(root) and record['version']==1
    files=record['files'];assert isinstance(files,list) and 0<len(files)<=MAX_FILES
    stage=pathlib.Path(tempfile.mkdtemp(prefix='.restore-',dir=root.parent))
    total=0;seen=set()
    try:
        for item in files:
            name=item['path'];assert valid(name) and name not in seen
            seen.add(name);data=base64.b64decode(item['data'],validate=True)
            total+=len(data);assert total<=MAX
            assert hashlib.sha256(data).hexdigest()==item['sha256']
            target=stage/name;target.parent.mkdir(parents=True,exist_ok=True)
            target.write_bytes(data);target.chmod(0o600)
        old=root.parent/'previous'
        if old.exists() or old.is_symlink():
            # A worker died between the steps below; go on where it was.
            dirs(old)
            if root.exists(): keep_skills(old,root);shutil.rmtree(old)
            else: os.rename(old,root)
        if root.exists():
            dirs(root);os.rename(root,old)
        os.rename(stage,root)
        if old.exists():
            if sys.argv[3:]==['keep-skills']: keep_skills(old,root)
            shutil.rmtree(old)
    finally:
        if stage.exists(): shutil.rmtree(stage)
    (root.parent/'restore.json').unlink()
elif action=='fresh':
    # Fork/edit deliberately clears the retained runtime, never user workspace files.
    for target in (root,root.parent/'previous'):
        if target.exists() or target.is_symlink():
            dirs(target);shutil.rmtree(target)
    dirs(root)
elif action=='snapshot':
    files=[];total=0
    for name,p in state_files():
        regular(p)
        if DB.fullmatch(name):
            fd,tmp=tempfile.mkstemp(prefix='.snapshot-',dir=root.parent);os.close(fd)
            try:
                src=sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True)
                dst=sqlite3.connect(tmp);src.backup(dst);dst.close();src.close()
                data=read(pathlib.Path(tmp))
            finally: os.unlink(tmp)
        else: data=read(p)
        total+=len(data);assert total<=MAX and len(files)<MAX_FILES
        files.append({'path':name,'data':base64.b64encode(data).decode(),'sha256':hashlib.sha256(data).hexdigest()})
    assert any(x['path'].startswith('sessions/') for x in files)
    payload=json.dumps({'version':1,'home':str(root),'files':files},separators=(',',':')).encode()
    assert len(payload)<=MAX_ENCODED
    target=root.parent/'snapshot.json'
    if target.exists() or target.is_symlink():
        regular(target,MAX_ENCODED);target.unlink()
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f: f.write(payload)
    # Chunk reads stay within the shared no-follow media reader's 10 MiB cap.
    chunks=[]
    for index,offset in enumerate(range(0,len(payload),CHUNK_SIZE)):
        chunk=root.parent/('snapshot-'+str(index)+'.part')
        if chunk.exists() or chunk.is_symlink():
            regular(chunk);chunk.unlink()
        fd=os.open(chunk,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as f:f.write(payload[offset:offset+CHUNK_SIZE])
        chunks.append(str(index))
    target.unlink()
    print(hashlib.sha256(payload).hexdigest()+':'+str(len(chunks)))
elif action=='purge':
    for p in root.parent.glob('snapshot-*.part'):
        assert re.fullmatch(r'snapshot-\d+\.part',p.name)
        p.unlink()
elif action=='config':
    dirs(root)
    data=base64.b64decode(sys.argv[3],validate=True);assert len(data)<512*1024
    target=root/'config.toml'
    if target.exists() or target.is_symlink():
        regular(target);target.unlink()
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    assert os.fstat(fd).st_nlink==1
    with os.fdopen(fd,'wb') as f:f.write(data)
elif action=='hold':
    # The hooks of the running app-server wait as long as this file exists.
    dirs(root)
    os.close(os.open(hold_marker(),os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600))
elif action=='release':
    marker=hold_marker()
    if marker.exists() or marker.is_symlink(): marker.unlink()
elif action=='calls':
    thread=sys.argv[3];assert re.fullmatch(r'[0-9a-f-]{36}',thread)
    rollouts=[p for name,p in state_files() if name.endswith(thread+'.jsonl')]
    assert len(rollouts)==1
    sizes=[regular(p,float('inf')).st_size for _,p in state_files()]
    fits=sum(sizes)<=MAX*9//10 and len(sizes)<MAX_FILES
    # What does not fit stays with its worker, and may be too large to read.
    print(json.dumps({**open_calls(read(rollouts[0]) if fits else b''),'fits':fits}))
else: raise ValueError('Unknown state action')
"""
)
