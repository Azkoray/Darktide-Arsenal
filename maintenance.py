"""Local maintenance. No downloads or uploads."""
import ctypes as c
from ctypes import wintypes as w
import os, sys, uuid, json
from pathlib import Path
import setup_preview as setup

TITLE="Darktide Arsenal"
DML="https://www.nexusmods.com/warhammer40kdarktide/mods/19"
DMF="https://www.nexusmods.com/warhammer40kdarktide/mods/8"

def choose(title, description, choices):
    # TASKDIALOGCONFIG uses packed Win32 layout.
    P,S,U=c.c_void_p,c.c_wchar_p,c.c_uint
    class Button(c.Structure):
        _pack_=1
        _fields_=[("number",c.c_int),("caption",S)]
    class Config(c.Structure):
        _pack_=1
        _fields_=[("size",U),("parent",P),("instance",P),("flags",U),("common",U),
            ("title",S),("icon",P),("heading",S),("content",S),("count",U),
            ("buttons",c.POINTER(Button)),("default",c.c_int),("nr",U),("radio",P),
            ("dr",c.c_int),("verify",S),("expanded",S),("expand",S),("collapse",S),
            ("footerIcon",P),("footer",S),("callback",P),("data",P),("width",U)]
    buttons=(Button*len(choices))(*(Button(i,label) for i,label in choices))
    cfg=Config(c.sizeof(Config),None,None,0x18,8,TITLE,None,title,description,len(choices),buttons,2)
    result=c.c_int()
    hr=c.windll.comctl32.TaskDialogIndirect(c.byref(cfg),c.byref(result),None,None)
    if hr: raise RuntimeError("Windows task dialog unavailable")
    return result.value

def desktop():
    buf=c.create_unicode_buffer(32768)
    if c.windll.shell32.SHGetFolderPathW(None,16,None,0,buf)!=0 or not buf.value:
        raise RuntimeError("Desktop folder unavailable")
    return Path(buf.value)

def shortcut(folder, exe):
    # Use the Windows Shell Link COM object without a script host.
    target=folder/(TITLE+".lnk")
    if target.exists():raise RuntimeError("A shortcut already exists.")
    ole=c.oledll.ole32
    def guid(s):return c.create_string_buffer(uuid.UUID(s).bytes_le)
    def call(obj,index,types,*args):
        table=c.cast(obj,c.POINTER(c.POINTER(c.c_void_p))).contents
        return c.WINFUNCTYPE(c.HRESULT,c.c_void_p,*types)(table[index])(obj,*args)
    link=c.c_void_p()
    persist=c.c_void_p()
    ole.CoInitialize(None)
    try:
        ole.CoCreateInstance(guid("00021401-0000-0000-c000-000000000046"),None,1,
                             guid("000214f9-0000-0000-c000-000000000046"),c.byref(link))
        call(link,20,[w.LPCWSTR],str(exe))
        call(link,9,[w.LPCWSTR],str(exe.parent))
        call(link,0,[c.c_void_p,c.c_void_p],guid("0000010b-0000-0000-c000-000000000046"),c.byref(persist))
        call(persist,6,[w.LPCWSTR,w.BOOL],str(target),True)
    finally:
        for obj in (persist,link):
            if obj:call(obj,2,[])
        ole.CoUninitialize()
    return target

def report(game, data, version, mod, current):
    mods=game/"mods"
    order=mods/"mod_load_order.txt"
    info={"arsenal":version,"platform":"Windows x64","loader_list_found":order.is_file(),
          "framework_found":(mods/"dmf/dmf.mod").is_file(),
          "managed_install":setup.managed(mods/"AccountTracker"),
          "mod_files_current":bool(current),"game_running":mod.get("game_running"),
          "live_mod_signal":bool(mod.get("active"))}
    data.mkdir(parents=True,exist_ok=True)
    path=data/("Arsenal-check-"+uuid.uuid4().hex[:8]+".json")
    with path.open("x",encoding="utf8") as f:json.dump(info,f,indent=2)
    return path

def remove_mod(game):
    mods=game/"mods"
    folder=mods/"AccountTracker"
    order=mods/"mod_load_order.txt"
    if not setup.managed(folder):raise RuntimeError("No managed AccountTracker found. No changes made.")
    backup=game/("AccountTracker.removed-"+uuid.uuid4().hex[:10])
    raw=order.read_bytes() if order.is_file() else None
    if raw is not None:
        text=raw.decode("utf-8-sig")
        bom=raw[:3] if raw.startswith(b"\xef\xbb\xbf") else b""
        kept=[line for line in text.splitlines(True) if line.split("--",1)[0].strip().lower()!="accounttracker"]
        updated=bom+"".join(kept).encode("utf8")
        initial=mods/"mod_load_order.before-arsenal.bak"
        if initial.is_file() and raw==initial.read_bytes()+b"\r\nAccountTracker\r\n":
            updated=raw[:-len(b"\r\nAccountTracker\r\n")]
    folder.rename(backup)
    tmp=mods/("arsenal-"+uuid.uuid4().hex+".tmp")
    try:
        if raw is not None and updated!=raw:
            (backup/"order-before-removal.txt").open("xb").write(raw)
            with tmp.open("xb") as f:f.write(updated)
            if order.read_bytes()!=raw:raise RuntimeError("Mod list changed. Retry.")
            tmp.replace(order)
    except Exception:
        backup.rename(folder)
        raise
    finally:
        tmp.unlink(missing_ok=True)
    return backup
