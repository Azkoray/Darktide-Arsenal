"""Local preview launcher. Only installs our own mod after the player's confirmation."""
from pathlib import Path
import os
import shutil
import tempfile
import json

ROOT=Path(__file__).resolve().parent
MOD=Path("scripts/mods/AccountTracker/AccountTracker.lua")
TAG=".arsenal-preview"

def enabled(data):
    return any(line.split("--",1)[0].strip().casefold()=="accounttracker"
               for line in data.decode("utf-8-sig").splitlines())

def managed(folder):
    try:
        tag=folder/TAG
        if not folder.is_dir() or not tag.is_file(): return False
        if any(p.stat(follow_symlinks=False).st_file_attributes & 0x400 for p in (folder,tag) if os.name=="nt"): return False
        return tag.read_text(encoding="utf8").strip() in ("Arsenal preview","Darktide Arsenal")
    except (OSError,ValueError):return False

def inspect(game):
    mods=game/"mods"
    order=mods/"mod_load_order.txt"
    if not (game/"binaries"/"Darktide.exe").is_file():
        return "Select the Darktide game folder."
    if not order.is_file():
        return "Install Darktide Mod Loader first."
    if not (mods/"dmf"/"dmf.mod").is_file():
        return "Install Darktide Mod Framework first."
    if (mods/"AccountTracker").exists() and not managed(mods/"AccountTracker"):
        return "AccountTracker is already installed in this folder and is managed outside this package. Your existing mod was left in place."
    return ""

def install(game,appdata,source):
    reason=inspect(game)
    if reason:
        raise RuntimeError(reason)
    mods=game/"mods"
    order=mods/"mod_load_order.txt"
    folder=mods/"AccountTracker"
    version=(source/MOD).read_text(encoding="utf8")
    location=appdata/"Fatshark"/"Darktide"
    location.mkdir(parents=True,exist_ok=True)
    original=order.read_bytes()
    active=enabled(original)
    with tempfile.TemporaryDirectory(dir=mods) as t:
        stage=Path(t)/"new"
        shutil.copytree(source,stage)
        pinned="local data_folder = "+json.dumps(location.as_posix(),ensure_ascii=False)
        (stage/MOD).write_text(version.replace("local data_folder = nil",pinned),encoding="utf8")
        (stage/TAG).write_text("Darktide Arsenal",encoding="utf8")
        old=Path(t)/"old"
        if folder.exists():
            old=game/"AccountTracker.previous"
            if old.exists():
                old=game/("AccountTracker.previous-"+os.urandom(4).hex())
            folder.rename(old)
        try:
            stage.rename(folder)
            if not active:
                backup=mods/"mod_load_order.before-arsenal.bak"
                if not backup.exists():
                    backup.write_bytes(original)
                if order.read_bytes()!=original:
                    raise RuntimeError("Mod list changed. Retry.")
                update=Path(t)/"order"
                update.write_bytes(original+b"\r\nAccountTracker\r\n")
                update.replace(order)
        except Exception:
            if folder.exists():
                folder.rename(stage)
            if old.exists():
                old.rename(folder)
            raise

