"""The transcript in which the Claude CLI keeps the conversation of a chat.

The CLI marks the call it deferred with an attachment. Resumed with that mark, it
carries the call out before anything else; the call's result settles it.
"""

from __future__ import annotations

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.engines.shared.guest_programs import run_guest_program
from apps.harness.engines.shared.session_files import RecordLayout

#: The CLI refuses a transcript without a message of the user.
#: LEGACY(engine-session-copies): releases before 1.0 resumed each session from a
#: copy they had put into a folder of its own; the chat goes on where it was last.
TRANSCRIPTS = RecordLayout(
    engine="claude",
    record="projects/*/{id}.jsonl",
    begun=('"type":"user"',),
    homes=("config", "config/resume-*"),
)

# Kept standalone so that exactly this program runs, with python3 -I -c. It reads
# the transcript line by line: one with many images is far too large to hold.
_TRANSCRIPT_PROGRAM = r"""
import json,mmap,os,pathlib,sys
assert sys.argv[1]=='drop-deferral'
MARK,RESULT=b'"hook_deferred_tool"',b'"tool_result"'
def parsed(line):
    # A crash may have cut a line off; it stays as it is.
    try: row=json.loads(line)
    except ValueError: return {}
    return row if isinstance(row,dict) else {}
def dicts(value):
    return [x for x in value if isinstance(x,dict)] if isinstance(value,list) else []
def marked(path):
    if not path.stat().st_size: return False
    with open(path,'rb') as file, mmap.mmap(file.fileno(),0,access=mmap.ACCESS_READ) as text:
        return text.find(MARK)>=0
def open_marks(path):
    marks,answered={},set()
    with open(path,'rb') as lines:
        for line in lines:
            if MARK not in line and RESULT not in line: continue
            row=parsed(line)
            uuid,mark,message=map(row.get,('uuid','attachment','message'))
            if uuid and isinstance(mark,dict) and mark.get('type')=='hook_deferred_tool':
                marks[uuid]=(mark.get('toolUseID'),row.get('parentUuid'))
            if isinstance(message,dict):
                answered.update(x.get('tool_use_id') for x in dicts(message.get('content')))
    return {uuid:parent for uuid,(call,parent) in marks.items() if call not in answered}
def without(marks,line):
    if not any(uuid.encode() in line for uuid in marks): return line
    row=parsed(line)
    if row.get('uuid') in marks: return b''
    parent=row.get('parentUuid')
    if parent not in marks: return line
    while parent in marks: parent=marks[parent]
    row['parentUuid']=parent
    return json.dumps(row,ensure_ascii=False,separators=(',',':')).encode()+b'\n'
os.umask(0o077)
for path in pathlib.Path(sys.argv[2]).glob(sys.argv[3]):
    marks=open_marks(path) if marked(path) else {}
    if not marks: continue
    fresh=path.with_name(path.name+'.tmp')
    if fresh.exists() or fresh.is_symlink(): fresh.unlink()
    with open(path,'rb') as lines, open(fresh,'wb') as out:
        for line in lines: out.write(without(marks,line))
    os.replace(fresh,path)
"""


async def drop_deferral(accessor: WorkspaceAccessor, home: str, session: str) -> None:
    """Make the transcript ready for a turn that begins with a new message.

    Without its mark, a call that nobody continued counts as interrupted instead of
    being carried out before the user's message. What follows the mark is linked to
    the entry before it.
    """
    record = TRANSCRIPTS.record.format(id=session)
    await run_guest_program(
        accessor, _TRANSCRIPT_PROGRAM, "drop-deferral", home, record
    )
