"""The home of a Codex thread in the workspace, while an app-server works with it.

The thread's record and all else that Codex keeps stay there from turn to turn. A
turn renews the configuration. While it is to leave its worker, it looks into the
record and has a marker file that keeps back its next steps.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import TypeAdapter

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.engines.shared.guest_programs import run_guest_program
from apps.harness.engines.shared.session_files import RecordLayout

#: Codex silently begins anew from a record without a message of the user. Threads
#: have the first mark in it, those of older versions the second.
THREADS = RecordLayout(
    engine="codex",
    record="sessions/*/*/*/rollout-*{id}.jsonl",
    begun=('"UserMessage"', '"user_message"'),
)

# Kept standalone so that exactly this program runs, with python3 -I -c.
HOME_PROGRAM = r"""
import base64,json,math,os,pathlib,re,stat,sys
root=pathlib.Path(sys.argv[2])
pattern=r'/workspace/\.opencuria/harness/codex/[0-9a-f-]{36}/config'
assert re.fullmatch(pattern,str(root))
def dirs(p):
    cur=pathlib.Path('/')
    for part in p.parts[1:]:
        cur=cur/part
        if not (cur.exists() or cur.is_symlink()):
            # Another chat may create it at the same time.
            try: cur.mkdir(mode=0o700)
            except FileExistsError: pass
        assert stat.S_ISDIR(cur.lstat().st_mode)
def create(p):
    return os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
def marker(number):
    assert re.fullmatch(r'[1-9]\d{0,8}',number)
    return root/('hold-'+number)
def entries(record):
    # The last line may be on its way still. One that a crash cut off stays.
    for index,line in enumerate(record):
        if not line.endswith(b'\n'): return
        if (b'"call_id"' in line or b'"item_completed"' in line
                or b'"task_started"' in line or b'"token_' in line):
            try: row=json.loads(line)
            except ValueError: continue
            yield index,row['type'],row['payload']
def spoken(payload):
    output=payload.get('output')
    if isinstance(output,list):
        output=next((x.get('text') for x in output if isinstance(x,dict)),'')
    return output if isinstance(output,str) else ''
def open_calls(record):
    # A script that takes long goes on in the background; its number tells which.
    # The usage of a response is recorded at once, the total only after its calls.
    calls={};scripts={};done=[];used=[]
    for index,kind,payload in entries(record):
        kind=payload.get('type') or kind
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
    first=min(began,default=math.inf)
    return {'calls':{key:call[0] for key,call in calls.items()},
            'scripts':len(began),'carried_out':[key for at,key in done if at>first],
            'unreported':used}
os.umask(0o077)
action=sys.argv[1]
dirs(root)
if action=='config':
    data=base64.b64decode(sys.argv[3],validate=True);assert len(data)<512*1024
    # Holds are for the hooks of the app-server they were placed for.
    for stale in (root/'config.toml',*root.glob('hold-*')): stale.unlink(missing_ok=True)
    with os.fdopen(create(root/'config.toml'),'wb') as f: f.write(data)
elif action=='hold':
    # The hooks of the running app-server wait as long as this file exists.
    os.close(create(marker(sys.argv[3])))
elif action=='release':
    marker(sys.argv[3]).unlink(missing_ok=True)
elif action=='calls':
    record,=(x for x in root.glob(sys.argv[3]) if not x.is_symlink())
    with open(record,'rb') as lines: print(json.dumps(open_calls(lines)))
else: raise ValueError('Unknown action')
"""


async def home_action(
    accessor: WorkspaceAccessor, action: str, home: str, *args: str
) -> str:
    """Run one action of the program on *home* in the workspace."""
    return await run_guest_program(accessor, HOME_PROGRAM, action, home, *args)


@dataclass(frozen=True)
class ResponseUsage:
    """The tokens of one response of the model."""

    input_tokens: int
    output_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class OpenCalls:
    """What the thread's own record says about the calls of its running turn."""

    #: The calls without a recorded result: the tool of each by its id.
    calls: dict[str, str]
    #: How many scripts of the model run.
    scripts: int
    #: The calls that ended since the oldest of these scripts began.
    carried_out: list[str]
    #: The responses Codex has not added to a total it reported.
    unreported: list[ResponseUsage] = field(default_factory=list[ResponseUsage])


_OPEN_CALLS = TypeAdapter(OpenCalls)


async def read_open_calls(
    accessor: WorkspaceAccessor, home: str, thread: str
) -> OpenCalls:
    """Read from *home* what the running turn of *thread* waits for."""
    record = THREADS.record.format(id=thread)
    return _OPEN_CALLS.validate_json(await home_action(accessor, "calls", home, record))
