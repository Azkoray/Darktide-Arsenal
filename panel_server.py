import arsenal_link
import base64
import ctypes
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import watcher
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PANEL_HOST = "127.0.0.1"
PANEL_PORT = 47891
if "--no-open" in sys.argv:
    test_port = os.environ.get("ARSENAL_LOCAL_TEST_PORT", "")
    if test_port.isdecimal() and 1024 <= int(test_port) <= 65535:
        PANEL_PORT = int(test_port)
PANEL_URL = f"http://{PANEL_HOST}:{PANEL_PORT}/"
MOD_STATUS_PATH = os.path.join(os.path.dirname(watcher.SNAPSHOT_PATH), "account_tracker_status.json")
LANG_PATH = os.path.join(os.path.dirname(watcher.SNAPSHOT_PATH), "arsenal_language.json")
ARMOURY_SOUND = os.path.join(watcher.USER_DIR, "armoury-notification.mp3")
LANG_CODES = frozenset("en tr de es fr it ja ko pl pt-BR ru zh".split())

def panel_language():
    try:
        with open(LANG_PATH, encoding="utf8") as f:
            code = json.loads(f.read(32))
        if isinstance(code,str) and code in LANG_CODES:
            return code
    except (OSError, ValueError):
        pass
    return None

ALLOWED_ARCHS = {"zealot", "broker", "dauntless", "cryptic", "psyker", "veteran", "ogryn", "adamant"}
ALLOWED_CURIO_STATS = {"toughness", "health", "stamina", "wound"}
def validate_targets_payload(obj):
    if not isinstance(obj, dict):
        raise ValueError("Geçersiz JSON yapısı")
    raw_weapons = obj.get("weapons")
    raw_curios = obj.get("curios")
    if not isinstance(raw_weapons, list) or not isinstance(raw_curios, list):
        raise ValueError("weapons ve curios listeleri zorunlu")
    if len(raw_weapons) > 60 or len(raw_curios) > 40:
        raise ValueError("Hedef sayısı limiti aşıldı")

    clean_weapons = []
    for w in raw_weapons:
        if not isinstance(w, dict):
            continue
        arch = str(w.get("archetype") or "").strip().lower()
        name_c = str(w.get("name_contains") or "").strip().lower()[:60]
        dumps = [str(d).strip()[:30] for d in (w.get("dumps") or []) if str(d).strip()]
        if arch not in ALLOWED_ARCHS or not name_c or not dumps:
            continue
        entry = {
            "archetype": arch,
            "name_contains": name_c,
            "dumps": dumps[:3],
            "note": str(w.get("note") or "Hedef Eşya").strip()[:40],
        }
        mk = str(w.get("mark_contains") or "").strip().lower()[:20]
        if mk:
            entry["mark_contains"] = mk
        clean_weapons.append(entry)

    clean_curios = []
    for c in raw_curios:
        if not isinstance(c, dict):
            continue
        arch = str(c.get("archetype") or "").strip().lower()
        stat_c = str(c.get("stat_contains") or "").strip().lower()
        if arch not in ALLOWED_ARCHS or stat_c not in ALLOWED_CURIO_STATS:
            continue
        entry = {
            "archetype": arch,
            "stat_contains": stat_c,
            "max_owned_count": max(1, min(3, int(c.get("max_owned_count") or 1))),
            "note": str(c.get("note") or "Curio Hedefi").strip()[:40],
        }
        if c.get("min_pct") is not None:
            entry["min_pct"] = max(1, min(30, int(c["min_pct"])))
        if c.get("min_stamina") is not None:
            entry["min_stamina"] = max(1, min(5, int(c["min_stamina"])))
        if c.get("min_power") is not None:
            entry["min_power"] = max(50, min(85, int(c["min_power"])))
        clean_curios.append(entry)

    result = {"weapons": clean_weapons, "curios": clean_curios}
    watcher.normalize_stamina_targets(result)
    return result


def valid_alert(key, value):
    if key in ("sound", "visual", "only_targets"):
        return type(value) is bool
    return key == "alert_volume" and type(value) is int and 0 <= value <= 100


class PanelState:
    def __init__(self, daemon=False):
        self.token = secrets.token_hex(32)
        self.daemon = daemon
        self.lock = threading.Lock()
        self.run_lock = threading.Lock()
        self.last_seen = time.time()
        self.tabs = 0
        self.bye_deadline = None
        self.sound_lock = threading.Lock()
        self.last_sound_scan = None
        self.alert_path = os.path.join(os.path.dirname(watcher.STATE_PATH), "alerts.json")
        prefs = watcher.load_json_safe(self.alert_path)
        self.alerts = {k:v for k,v in prefs.items() if valid_alert(k,v)} if isinstance(prefs,dict) else {}
        self.start_scan = watcher.load_json_safe(watcher.STATE_PATH).get("last_auto_scan")

    def sound_for_scan(self, scan, info):
        # Called with sound_lock by the background worker and browser fallback.
        if not scan or scan != info.get("last_auto_scan") or scan == self.last_sound_scan:
            return True
        if (not os.path.isfile(ARMOURY_SOUND) or
                not self.alerts.get("sound", True) or not self.alerts.get("alert_volume", 100) or
                (self.alerts.get("only_targets") and not info.get("last_auto_matches"))):
            self.last_sound_scan = scan
            return True
        if not play_notification_sound(self.alerts.get("alert_volume", 100)):
            return False
        self.last_sound_scan = scan
        watcher.log("Panel: automatic scan audio started")
        return True

    def touch(self):
        with self.lock:
            self.last_seen = time.time()
            self.bye_deadline = None

    def schedule_bye(self, grace_seconds=4.5):
        if self.daemon:
            return
        with self.lock:
            self.bye_deadline = time.time() + grace_seconds


def is_port_in_use(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


def play_notification_sound(volume):
    """Use Windows playback so focused tabs and browser autoplay do not affect alerts."""
    if os.name != "nt" or not os.path.isfile(ARMOURY_SOUND):
        return False
    mci = ctypes.windll.winmm.mciSendStringW
    alias = "arsenal_" + secrets.token_hex(8)
    if mci(f'open "{ARMOURY_SOUND}" type mpegvideo alias {alias}', None, 0, None):
        return False
    if (mci(f"setaudio {alias} volume to {volume * 10}", None, 0, None)
            or mci(f"play {alias}", None, 0, None)):
        mci(f"close {alias}", None, 0, None)
        return False
    duration = ctypes.create_unicode_buffer(32)
    result = mci(f"status {alias} length", duration, len(duration), None)
    seconds = int(duration.value) / 1000 if not result and duration.value.isdecimal() else 10
    timer = threading.Timer(min(60, seconds + 1), mci, args=(f"close {alias}", None, 0, None))
    timer.daemon = True
    timer.start()
    return True


def _monitor_alerts(state):
    previous = state.start_scan
    while True:
        time.sleep(2)
        try:
            info = watcher.load_json_safe(watcher.STATE_PATH)
            scan = info.get("last_auto_scan")
            if not scan or scan == previous:
                continue
            with state.sound_lock:
                if not state.sound_for_scan(scan, info):
                    watcher.log("Panel: native notification audio unavailable")
                previous = scan
        except Exception:
            watcher.log("Panel: could not check automatic scan audio")


def get_mod_status(snapshot, now=None):
    now = now or datetime.now()
    signal = watcher.load_json_safe(MOD_STATUS_PATH)
    try:
        timestamp = datetime.strptime(signal.get("updated_at", ""), "%Y-%m-%d %H:%M:%S")
        age = (now - timestamp).total_seconds()
        active = signal.get("arsenal") is True and signal.get("active") is True and 0 <= age <= 90
    except (ValueError, TypeError, AttributeError):
        active = False
    inventories = []
    for char in (snapshot.get("characters") or {}).values():
        if not isinstance(char, dict):
            continue
        inventories.append({
            "archetype": str(char.get("archetype") or ""),
            "name": str(char.get("name") or ""),
            "updated_at": str(char.get("inventory_updated_at") or ""),
            "fresh": watcher.inventory_is_fresh(char, now),
        })
    game_running = None
    try:
        flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        result = subprocess.run([os.path.join(os.environ["SystemRoot"],"System32","tasklist.exe"), "/FI", "IMAGENAME eq Darktide.exe", "/FO", "CSV", "/NH"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                errors="replace", creationflags=flags, timeout=3)
        if result.returncode == 0:
            game_running = '"darktide.exe"' in result.stdout.lower()
    except (OSError, subprocess.SubprocessError):
        pass
    return {"active": active and game_running is not False, "game_running": game_running, "inventories": inventories}


def make_handler(state):
    allowed_hosts = {
        f"{PANEL_HOST}:{PANEL_PORT}",
        f"localhost:{PANEL_PORT}",
    }
    allowed_origins = {
        f"http://{PANEL_HOST}:{PANEL_PORT}",
        f"http://localhost:{PANEL_PORT}",
    }

    class PanelHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _check_host(self):
            host = (self.headers.get("Host") or "").strip().lower()
            return host in allowed_hosts

        def _check_origin(self):
            origin = (self.headers.get("Origin") or "").strip().lower()
            if not origin:
                return True
            return origin in allowed_origins

        def _send_json(self, code, data, extra_headers=None):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            try:
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                # The tab navigated away while the status or save was in progress.
                self.close_connection = True

        def _check_token(self):
            hdr = self.headers.get("X-Panel-Token", "")
            if hdr and secrets.compare_digest(hdr, state.token):
                return True
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            qtok = (qs.get("t") or [""])[0]
            return bool(qtok and secrets.compare_digest(qtok, state.token))

        def do_GET(self):
            if not self._check_host():
                self.send_error(403)
                return

            parsed = urllib.parse.urlparse(self.path)

            if parsed.path in ("/favicon.ico", "/favicon.svg"):
                svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="12" fill="#10151e"/><polygon fill="#f3c761" points="7,51 29,10 35,10 31,22 16,51"/><polygon fill="#d59536" points="35,10 57,51 47,51 31,22"/><polygon fill="#ffe8a3" points="32,30 40,43 32,40 24,43"/><polygon fill="#eab24a" points="24,48 32,45 40,48 32,54"/></svg>'
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("Content-Length", str(len(svg)))
                self.end_headers()
                self.wfile.write(svg)
                return

            if parsed.path in ("/assets/flank_left.jpg", "/assets/flank_right.jpg", "/assets/bg_wallpaper.jpg"):
                fname = os.path.basename(parsed.path)
                fpath = os.path.join(BASE_DIR, "assets", fname)
                if not os.path.isfile(fpath):
                    self.send_error(404)
                    return
                with open(fpath, "rb") as f:
                    img_bytes = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(img_bytes)))
                self.end_headers()
                self.wfile.write(img_bytes)
                return

            if parsed.path == "/health":
                # Read-only liveness check used by offline HTML to redirect to live panel
                self._send_json(200, {"ok": True,"app":"ArsenalLocal","version": watcher.APP_VERSION}, extra_headers={"Access-Control-Allow-Origin": "null"})
                return

            if parsed.path == "/api/tab" and not state.daemon:
                if not self._check_token():
                    self._send_json(403, {"ok":False})
                    return
                with state.lock:
                    state.tabs += 1
                    state.bye_deadline = None
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.close_connection = True
                    old = None
                    while True:
                        version = str(os.stat(watcher.HTML_OUT_PATH).st_mtime_ns)
                        line = "data: " + version if version != old else ":"
                        self.wfile.write((line+"\n\n").encode())
                        self.wfile.flush()
                        old = version
                        time.sleep(2)
                except OSError:
                    pass
                finally:
                    with state.lock:
                        state.tabs -= 1
                        if not state.tabs:
                            state.bye_deadline = time.time()+15
                return

            if parsed.path == "/api/changes":
                if not self._check_token():
                    self._send_json(403, {"ok":False})
                    return
                version = urllib.parse.parse_qs(parsed.query).get("version", [""])[0]
                state.touch()
                try:
                    for _ in range(25):
                        current = str(os.stat(watcher.HTML_OUT_PATH).st_mtime_ns)
                        if current != version:
                            break
                        time.sleep(1)
                    self._send_json(200, {"version":current})
                except (ConnectionError, TimeoutError):
                    pass
                return

            if parsed.path == "/api/status":
                if not self._check_token():
                    self._send_json(403, {"ok": False, "error": "Yetkisiz istek"})
                    return
                state.touch()
                try:
                    html_mtime = str(os.stat(watcher.HTML_OUT_PATH).st_mtime_ns)
                except Exception:
                    html_mtime = 0
                snapshot = watcher.load_json_safe(watcher.SNAPSHOT_PATH, fallback_bak=True)
                info = watcher.load_json_safe(watcher.STATE_PATH)
                profile = info.get("profile", "")
                snapshot["characters"] = watcher.profile_snapshot(snapshot, info) if profile else {}
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "shop": arsenal_link.status(),
                        "daemon": state.daemon,
                        "profile": profile, "version": watcher.APP_VERSION,
                        "alerts": state.alerts,
                        "html_mtime": html_mtime,
                        "mod": get_mod_status(snapshot),
                        "curio_progress": watcher.curio_target_progress(
                            watcher.load_json_safe(watcher.profile_targets(profile)) if profile else {},
                            snapshot.get("characters", {}),
                        ),
                    },
                )
                return

            if parsed.path in ("/", "/index.html"):
                state.touch()
                try:
                    with open(watcher.HTML_OUT_PATH, "r", encoding="utf-8") as f:
                        html_version = str(os.fstat(f.fileno()).st_mtime_ns)
                        html_txt = f.read()
                except Exception:
                    with state.run_lock:
                        watcher.run_watch(silent_toast=True)
                    with open(watcher.HTML_OUT_PATH, "r", encoding="utf-8") as f:
                        html_version = str(os.fstat(f.fileno()).st_mtime_ns)
                        html_txt = f.read()
                inject = (
                    f"<script>"
                    f"window.PANEL_TOKEN = {json.dumps(state.token)};"
                    f"window.ARSENAL_LANGUAGE = {json.dumps(panel_language())};"
                    f"window.ARSENAL_ALERTS = {json.dumps(state.alerts)};"
                    f"window.ARSENAL_ARMOURY_SOUND = {json.dumps(os.path.isfile(ARMOURY_SOUND))};"
                    f"window.PANEL_DAEMON = {json.dumps(state.daemon)};"
                    f"window.SETUP_CHECKED = {json.dumps(globals().get('SETUP_CHECKED',False))};"
                    f"window.PANEL_URL = {json.dumps(PANEL_URL)};"
                    f"window.PANEL_HTML_VERSION = {json.dumps(html_version)};"
                    f"</script>"
                )
                html_txt = html_txt.replace("<!--PANEL_BOOTSTRAP-->", inject, 1)
                body = html_txt.encode("utf-8")
                self.send_response(200)
                self.send_header("X-Frame-Options","DENY")
                self.send_header("Content-Security-Policy","frame-ancestors 'none'; base-uri 'none'; form-action 'none'; connect-src 'self'")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_error(404)

        def _refresh_after_save(self, warning, **options):
            try:
                watcher.run_watch(silent_toast=True, **options)
            except Exception:
                watcher.log("Panel: scan failed after saving settings")
                return warning
            return ""

        def do_POST(self):
            if not self._check_host() or not self._check_origin() or not self._check_token():
                self._send_json(403, {"ok": False, "error": "Yetkisiz istek"})
                return

            parsed = urllib.parse.urlparse(self.path)

            if parsed.path == "/api/shop-link":
                if (self.headers.get('Origin') not in allowed_origins or not secrets.compare_digest(self.headers.get("X-Panel-Token",""),state.token)
                    or self.headers.get_content_type()!="application/json" or parsed.query):
                    self.send_error(403)
                    return
                try:
                    size=int(self.headers.get('Content-Length',0))
                    if not 0<size<=40000:raise ValueError()
                    data=json.loads(self.rfile.read(size))
                    if not isinstance(data,dict):raise ValueError()
                    with state.run_lock:
                        arsenal_link.change(data,watcher)
                        if not data['enabled']:watcher.run_watch(silent_toast=True)
                    self._send_json(200,arsenal_link.status())
                except Exception:
                    self._send_json(400,{"ok":False})
                return

            if parsed.path == "/api/language":
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if not 0 < n <= 32:
                        raise ValueError()
                    code = json.loads(self.rfile.read(n))
                    if not isinstance(code,str) or code not in LANG_CODES:
                        raise ValueError()
                    with state.sound_lock:
                        if panel_language() != code:
                            os.makedirs(os.path.dirname(LANG_PATH), exist_ok=True)
                            watcher.save_json_atomic(LANG_PATH, code)
                    self._send_json(200, {"ok":True})
                except ValueError:
                    self._send_json(400, {"ok":False})
                except OSError:
                    self._send_json(500, {"ok":False})
                return

            if parsed.path == "/api/ping":
                state.touch()
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/bye":
                state.schedule_bye(15)
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/alerts":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if not 0 < length <= 256:
                        raise ValueError()
                    change = json.loads(self.rfile.read(length))
                    if not isinstance(change,dict) or not change or any(
                            not valid_alert(k,v) for k,v in change.items()):
                        raise ValueError()
                    with state.sound_lock:
                        prefs = {**state.alerts, **change}
                        watcher.save_json_atomic(state.alert_path, prefs)
                        state.alerts = prefs
                    self._send_json(200, prefs)
                except (ValueError,TypeError):
                    self._send_json(400, {"ok":False})
                except OSError:
                    self._send_json(500, {"ok":False})
                return

            if parsed.path == "/api/scan-sound":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if not 0 < length <= 256:
                        raise ValueError()
                    scan = str(json.loads(self.rfile.read(length)).get("scan") or "")
                    with watcher.scan_lock(), state.sound_lock:
                        info = watcher.load_json_safe(watcher.STATE_PATH)
                        ok = state.sound_for_scan(scan, info)
                    self._send_json(200 if ok else 500, {"ok": ok})
                except Exception:
                    self._send_json(500, {"ok": False})
                return

            if parsed.path == "/api/rescan":
                state.touch()
                try:
                    shop = arsenal_link.status()
                    if shop["enabled"] and get_mod_status(watcher.load_json_safe(watcher.SNAPSHOT_PATH))["game_running"] is False:
                        self._send_json(200, {"ok": True, "shop": arsenal_link.request_scan()})
                        return
                    with state.run_lock:
                        result = watcher.run_watch(silent_toast=True)
                    warning = "Güncel mağaza alınamadı; son kayıt gösteriliyor." if result else ""
                    self._send_json(200, {"ok": True, "warning": warning})
                except Exception as e:
                    self._send_json(500, {"ok": False, "error": str(e)})
                return

            if parsed.path == "/api/targets":
                state.touch()
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if length <= 0 or length > 65536:
                        raise ValueError("Geçersiz içerik boyutu")
                    raw = self.rfile.read(length).decode("utf-8")
                    submitted = json.loads(raw)
                    clean = validate_targets_payload(submitted)
                    with state.run_lock, watcher.scan_lock():
                        info = watcher.load_json_safe(watcher.STATE_PATH)
                        profile = info.get("profile")
                        snapshot = watcher.load_json_safe(watcher.SNAPSHOT_PATH, fallback_bak=True)
                        if (not profile or profile != submitted.get("profile") or
                                watcher.profile_members(watcher.roster_snapshot(snapshot)) != info.get("game_members")):
                            self._send_json(409, {"ok": False, "error": "Profile changed"})
                            return
                        watcher.save_json_atomic(watcher.profile_targets(profile), clean)
                        warning = self._refresh_after_save(
                            "Hedefler kaydedildi. Mağaza güncellenemedi. Şimdi Tara ile tekrar dene."
                        )
                    watcher.log(
                        f"Targets updated via panel: {len(clean['weapons'])} weapons, {len(clean['curios'])} curios"
                    )
                    self._send_json(200, {"ok": True, "targets": watcher.load_json_safe(watcher.profile_targets(profile)) or clean, "warning": warning})
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            self.send_error(404)

    return PanelHandler


def _monitor_inventory(state):
    last = None
    pending = None
    while True:
        time.sleep(2)
        try:
            snap = watcher.load_json_safe(watcher.SNAPSHOT_PATH, fallback_bak=True)
            chars = watcher.roster_snapshot(snap)
            now = time.time()
            current = {(cid,key): end for cid,c in chars.items() for key in watcher.STORE_KEYS
                       if (end := watcher.store_deadline((c.get("stores") or {}).get(key))) > now}
            signature = (current, snap.get("updated_at"), json.dumps(chars, sort_keys=True), snap.get("wallets"),
                         snap.get("wallet_source"), snap.get("wallet_updated_at"), tuple(chars))
            if last and any(last[0].get(k)!=v for k,v in current.items()):
                pending = now + 12
            ready = pending and (now >= pending or (current and len(current)==2*len(chars)
                    and all(s.get("scanned_hour")==datetime.now().strftime("%Y-%m-%d %H")
                            for c in chars.values() for s in (c.get("stores") or {}).values())))
            if last != signature or ready:
                with state.run_lock:
                    watcher.run_watch(silent_toast=True, automatic=bool(ready))
                last = signature
                if ready:
                    pending = None
        except Exception:
            watcher.log("Sync failed, retrying")


def main():
    daemon = "--daemon" in sys.argv
    no_open = "--no-open" in sys.argv
    do_scan = True

    # If the persistent panel server is already running on 127.0.0.1:47891, just open it and exit
    if is_port_in_use(PANEL_HOST, PANEL_PORT):
        if not daemon and not no_open:
            webbrowser.open(PANEL_URL)
        return 0

    arsenal_link.restore()
    if do_scan or not os.path.exists(watcher.HTML_OUT_PATH) or watcher.load_json_safe(watcher.STATE_PATH).get("version") != watcher.APP_VERSION:
        try:
            watcher.run_watch(silent_toast=True)
        except Exception as e:
            watcher.log(f"Panel startup scan error: {e}")

    state = PanelState(daemon=daemon)
    ThreadingHTTPServer.allow_reuse_address = True
    try:
        httpd = ThreadingHTTPServer((PANEL_HOST, PANEL_PORT), make_handler(state))
    except OSError:
        if not daemon and not no_open:
            webbrowser.open(PANEL_URL)
        return 0

    threading.Thread(target=_monitor_alerts, args=(state,), daemon=True).start()
    threading.Thread(target=arsenal_link.monitor,args=(state,watcher,get_mod_status),daemon=True).start()
    threading.Thread(target=_monitor_inventory, args=(state,), daemon=True).start()

    if not daemon:
        def watchdog():
            while True:
                time.sleep(1.0)
                now = time.time()
                with state.lock:
                    bye = state.bye_deadline
                    if state.tabs:
                        continue
                    idle = now - state.last_seen
                if (bye is not None and now >= bye) or idle > 180.0:
                    httpd.shutdown()
                    return

        threading.Thread(target=watchdog, daemon=True).start()

    if not daemon and not no_open:
        webbrowser.open(PANEL_URL)
    elif no_open:
        print(f"PANEL_READY url={PANEL_URL}", flush=True)

    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
