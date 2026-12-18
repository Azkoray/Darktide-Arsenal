"""Windows launcher for the self-contained, local-first build."""
import ctypes as ct
from ctypes import wintypes as wt
from pathlib import Path
import json,os,re,sys,subprocess,winreg,hashlib,http.client
import setup_preview as setup
import maintenance as tools

TITLE="Darktide Arsenal"
GAME="Warhammer 40,000 DARKTIDE"
ROOT=Path(__file__).resolve().parent
SOURCE=ROOT/"mods"/"AccountTracker"
DATA=Path(os.environ["LOCALAPPDATA"])/"DarktideArsenal"
CONFIG=DATA/"installation.json"

def message(text,flags=0x40):
    return ct.windll.user32.MessageBoxW(None,text,TITLE,flags|0x10000)

def browse():
    class BrowseInfo(ct.Structure):
        _fields_=[("owner",wt.HWND),("root",ct.c_void_p),("display",wt.LPWSTR),
                  ("title",wt.LPCWSTR),("flags",wt.UINT),("callback",ct.c_void_p),
                  ("param",wt.LPARAM),("image",ct.c_int)]
    shell=ct.windll.shell32
    ole=ct.windll.ole32
    shell.SHBrowseForFolderW.argtypes=[ct.POINTER(BrowseInfo)]
    shell.SHBrowseForFolderW.restype=ct.c_void_p
    shell.SHGetPathFromIDListEx.argtypes=[ct.c_void_p,wt.LPWSTR,wt.DWORD,wt.DWORD]
    shell.SHGetPathFromIDListEx.restype=wt.BOOL
    ole.CoTaskMemFree.argtypes=[ct.c_void_p]
    ole.CoTaskMemFree.restype=None
    display=ct.create_unicode_buffer(260)
    path=ct.create_unicode_buffer(32768)
    info=BrowseInfo(None,None,ct.cast(display,wt.LPWSTR),"Select the Darktide folder",0x51)
    if ole.OleInitialize(None)<0:
        raise RuntimeError("Windows could not open the folder picker.")
    try:
        pidl=shell.SHBrowseForFolderW(ct.byref(info))
        if pidl:
            try:
                if not shell.SHGetPathFromIDListEx(pidl,path,len(path),0):
                    raise RuntimeError("Choose a folder on a local drive.")
                game=Path(path.value)
                return game.parent if game.name.lower() in ("binaries","mods") else game
            finally:
                ole.CoTaskMemFree(pidl)
    finally:
        ole.OleUninitialize()

def find_games():
    try:
        saved=json.loads(CONFIG.read_text(encoding="utf8"))
        if isinstance(saved,dict) and isinstance(saved.get("game"),str):
            yield Path(saved["game"])
    except (OSError,ValueError):
        pass
    roots=[Path(os.environ.get("ProgramFiles(x86)",r"C:\Program Files (x86)"))/"Steam"]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Valve\Steam") as key:
            roots.append(Path(winreg.QueryValueEx(key,"SteamPath")[0]))
    except OSError:
        pass
    for steam in dict.fromkeys(roots):
        yield steam/"steamapps/common"/GAME
        try:
            text=(steam/"steamapps/libraryfolders.vdf").read_text(encoding="utf-8-sig")
            for lib in re.findall(r'"path"\s*"([^"]+)"',text):
                yield Path(lib.replace("\\\\","\\"))/"steamapps/common"/GAME
        except (OSError,ValueError):
            pass

def installed(game,appdata):
    dest=game/"mods/AccountTracker"
    if not setup.managed(dest):return False
    pinned="local data_folder = "+json.dumps((appdata/"Fatshark/Darktide").as_posix(),ensure_ascii=False)
    try:
        for p in SOURCE.rglob("*"):
            if not p.is_file():continue
            rel=p.relative_to(SOURCE)
            expected=p.read_text(encoding="utf8")
            if rel==setup.MOD:expected=expected.replace("local data_folder = nil",pinned)
            if (dest/rel).read_text(encoding="utf8")!=expected:return False
        return setup.enabled((game/"mods/mod_load_order.txt").read_bytes())
    except (OSError,ValueError):
        return False

def running_here(game,tasks):
    # Another Steam library can contain an independent installation.
    kernel=ct.windll.kernel32
    kernel.OpenProcess.restype=ct.c_void_p
    for row in tasks.splitlines():
        if not row.lower().startswith(b'"darktide.exe"'):continue
        pid=int(row.split(b'"')[3])
        handle=ct.c_void_p(kernel.OpenProcess(0x1000,False,pid))
        if not handle:return True
        try:
            path=ct.create_unicode_buffer(32768)
            if not kernel.QueryFullProcessImageNameW(handle,0,path,ct.byref(ct.c_ulong(len(path)))):return True
            if (game/"binaries/Darktide.exe").samefile(path.value):return True
        finally:kernel.CloseHandle(handle)
    return False

def main():
    if not getattr(sys,"frozen",False):
        raise RuntimeError("Build the portable package first.")
    import panel_server, watcher
    managing = "--manage" in sys.argv or bool(ct.windll.user32.GetAsyncKeyState(0x10) & 0x8000)
    busy = panel_server.is_port_in_use(panel_server.PANEL_HOST,panel_server.PANEL_PORT)
    if busy:
        con=http.client.HTTPConnection(panel_server.PANEL_HOST,panel_server.PANEL_PORT,timeout=3)
        try:
            con.request("GET","/health")
            info=json.loads(con.getresponse().read(1024))
            if info.get("app")!="ArsenalLocal":
                raise ValueError()
        except Exception:
            raise RuntimeError(f"Local port {panel_server.PANEL_PORT} is busy.")
        finally:con.close()
        if info.get("version") != watcher.APP_VERSION:
            message("Close the old Arsenal panel, wait 20 seconds and retry.",0x30)
            return
    appdata=Path(os.environ["APPDATA"])
    game=next((g for g in find_games() if (g/"binaries/Darktide.exe").is_file()),None)
    if "--select-game" in sys.argv or not game:
        game=browse()
    if not game:return
    action=0
    if managing:
        action=tools.choose("Arsenal "+watcher.APP_VERSION, str(game), [
            (101,"Repair\nReinstall AccountTracker and check the load order."),
            (102,"Desktop shortcut"),
            (103,"Local diagnostic report\nNo names, IDs, paths or logs. Nothing is sent."),
            (104,"Uninstall mod\nKeep targets, settings and a backup.")])
        if action==102:
            path=tools.shortcut(tools.desktop(),Path(sys.executable))
            message("Shortcut created\n"+str(path))
            return
        if action==103:
            path=tools.report(game,DATA,watcher.APP_VERSION,panel_server.get_mod_status({}),installed(game,appdata))
            message("Local report saved\n"+str(path))
            os.startfile(str(path.parent))
            return
        if action not in (101,104):return
        if busy:
            message("Close the panel and retry after 20 seconds.")
            return
    while game and action!=104:
        problem=setup.inspect(game)
        if not problem:break
        if problem.startswith("Install"):
            url=tools.DMF if "Framework" in problem else tools.DML
            choice=tools.choose("Missing requirement",problem+"\n\n"+str(game),
                [(110,"Open Nexus Mods\n"+url),(111,"Choose another folder")])
            if choice==110:os.startfile(url)
            if choice!=111:return
        elif message(problem+"\n\n"+str(game)+"\n\nChoose another folder?",0x134)!=6:return
        game=browse()
    if not game:return
    if action or not installed(game,appdata):
        tasks=subprocess.check_output([str(Path(os.environ["SystemRoot"])/"System32/tasklist.exe"),"/FI","IMAGENAME eq Darktide.exe","/NH","/FO","CSV"],creationflags=subprocess.CREATE_NO_WINDOW,timeout=12)
        if running_here(game,tasks):
            message("Close Darktide and start Arsenal again.",0x30)
            return
        if action==104:
            if message(str(game)+"\n\nRemove the managed AccountTracker mod? Targets and settings stay on this PC.",0x124)==6:
                import arsenal_link
                arsenal_link.change({"enabled":False},watcher)
                backup=tools.remove_mod(game)
                message("Mod removed. Backup\n"+str(backup))
            return
        if message(str(game)+"\n\nInstall or update AccountTracker and enable it in the mod list?",0x124)!=6:return
        setup.install(game,appdata,SOURCE)
        if not installed(game,appdata):raise RuntimeError("Installation check failed.")
    DATA.mkdir(parents=True,exist_ok=True)
    config=json.dumps({"version":watcher.APP_VERSION,"game":str(game),"digest":hashlib.sha256(b"".join(p.read_bytes() for p in sorted(SOURCE.rglob("*")) if p.is_file())).hexdigest()})
    temp=CONFIG.with_suffix("."+str(os.getpid())+".tmp")
    temp.write_text(config,encoding="utf8")
    temp.replace(CONFIG)
    panel_server.SETUP_CHECKED = True
    panel_server.main()

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        message("Arsenal could not start\n\n"+str(exc)+"\n\nSee README.txt.",0x10)
        sys.exit(1)
