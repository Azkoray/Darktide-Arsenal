"""Optional Windows account link. No browser access, listener or startup task."""
import os, re, json, time, secrets, threading, urllib.request, urllib.error
from pathlib import Path
from datetime import datetime
from urllib.parse import urlencode
from shop_format import API_BASE, AUTH_REFRESH_URL, dpapi_protect, dpapi_unprotect, _jwt_exp, decode

HOME = Path(os.environ['LOCALAPPDATA'])/'DarktideArsenal'
FILE = HOME/'shop-link.bin'
LOCK = threading.RLock()
SESSION = None
STATUS = 'off'
NEXT = 0
WAKE = threading.Event()
PROGRESS = None
NEXT_SCAN = None
IDENT = re.compile(r'[A-Za-z0-9_-]{1,128}')
class Stop(Exception): pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kw):return None

def request(url,key):
    if not (url==AUTH_REFRESH_URL or url.startswith(API_BASE+'/web/') or url.startswith(API_BASE+'/store/')):
        raise Stop('blocked')
    req=urllib.request.Request(url,headers={'Authorization':'Bearer '+key,'Accept':'application/json','User-Agent':'Darktide-Arsenal/1.0.0'})
    try:
        with urllib.request.build_opener(NoRedirect).open(req,timeout=12) as resp:
            raw=resp.read(4194305)
            if len(raw)>4194304:raise Stop('wait')
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        with e:
            if e.code in (401,403):raise Stop('expired')
            if e.code==429 or e.code>=500:
                from email.utils import parsedate_to_datetime
                delay=e.headers.get('Retry-After','')
                try:delay=int(delay)
                except ValueError:
                    try:delay=parsedate_to_datetime(delay).timestamp()-time.time()
                    except Exception:delay=0
                raise Stop('wait',max(900,delay))
            raise Stop('wait')

def validate(obj):
    if not isinstance(obj,dict) or not IDENT.fullmatch(str(obj.get('Sub') or '')):raise ValueError()
    a=obj.get('AccessToken')
    r=obj.get('RefreshToken','') or ''
    if not isinstance(a,str) or not isinstance(r,str) or not re.fullmatch(r'[A-Za-z0-9_.~+/=-]{32,16384}',a) or (r and not re.fullmatch(r'[A-Za-z0-9_.~+/=-]{32,16384}',r)):raise ValueError()
    if (_jwt_exp(a) or 0)<=time.time():raise ValueError()
    return dict(Sub=str(obj['Sub']),AccessToken=a,RefreshToken=r)

def persist():
    tmp=FILE.with_suffix('.tmp')
    try:
        tmp.write_bytes(dpapi_protect(json.dumps(SESSION).encode()))
        os.replace(tmp,FILE)
    finally:tmp.unlink(missing_ok=True)

def restore():
    global SESSION,STATUS
    with LOCK:
        if not FILE.exists():return
        try:
            obj=json.loads(dpapi_unprotect(FILE.read_bytes()))
            if obj.get('enabled') is not True or not obj.get('members'):raise ValueError()
            SESSION=obj
            STATUS='on'
        except Exception:STATUS='blocked'

def change(payload,watcher):
    global SESSION,STATUS,NEXT
    with LOCK:
        if payload=={'enabled':False}:
            SESSION=None
            STATUS='off'
            FILE.unlink(missing_ok=True)
            FILE.with_suffix('.tmp').unlink(missing_ok=True)
            return
        if SESSION or payload.get('enabled') is not True:raise ValueError()
        auth=validate(payload.get('session'))
        chars=watcher.roster_snapshot(watcher.load_json_safe(watcher.SNAPSHOT_PATH))
        if not chars or len(chars)>32 or not all(IDENT.fullmatch(cid) and IDENT.fullmatch(str(c.get('archetype') or '')) for cid,c in chars.items()):raise ValueError()
        SESSION=dict(enabled=True,auth=auth,members=watcher.profile_members(chars),jitter=secrets.randbelow(291)+5,stores={})
        try:persist()
        except Exception:
            SESSION=None
            raise
        STATUS='on'
        NEXT=0

def status():
    with LOCK:
        return dict(enabled=SESSION is not None or FILE.exists(),
                    state='scanning' if PROGRESS is not None else STATUS,
                    progress=dict(PROGRESS) if PROGRESS is not None else None,
                    next_scan=SESSION.get('retry') if SESSION and STATUS == 'wait' else NEXT_SCAN)


def request_scan():
    # The same worker handles automatic and manual requests. Its timing
    # checks still apply, even if the button is pressed in multiple tabs.
    if SESSION is not None:
        WAKE.set()
    return status()

def merged(chars,w):
    with LOCK:
        if not SESSION or SESSION['members']!=w.profile_members(chars) or STATUS in ('blocked','expired','game'):return chars,False
        out={}
        used=False
        for cid,c in chars.items():
            stores=dict(c.get('stores') or {})
            for key,s in SESSION['stores'].get(cid,{}).items():
                if w.store_deadline(s)>time.time() and (w.store_deadline(stores.get(key))<=time.time() or s['scanned_at']>str((stores.get(key) or {}).get('scanned_at',''))):
                    stores[key]=s
                    used=True
            out[cid]=dict(c,stores=stores)
        return out,used

def tick(w,game):
    global STATUS,NEXT,PROGRESS,NEXT_SCAN
    with LOCK:
        session=SESSION
        now=time.time()
        if not session or now<NEXT or STATUS in ('blocked','expired'):return False
        NEXT=now+10
        auth=session['auth']
        sub=auth['Sub']
        snap=w.load_json_safe(w.SNAPSHOT_PATH)
        chars=w.roster_snapshot(snap)
        if session['members']!=w.profile_members(chars):raise Stop('blocked')
        if now<session.get('retry',0):STATUS='wait';return False
        if game(snap)['game_running'] is not False:
            changed=STATUS!='game'
            STATUS='game'
            NEXT_SCAN=None
            return changed
        resumed=STATUS=='game'
        STATUS='on'
    def check():
        if session is not SESSION:raise Stop('cancel')
    def fetch(url,key):
        check()
        data=request(url,key)
        check()
        return data
    def verify(key):
        roster=fetch(API_BASE+'/web/'+sub+'/summary',key)['characters']
        remote={str(c.get('id') or c.get('character_id')):c['archetype'] for c in roster}
        if len(roster)!=len(chars) or remote!={i:c.get('archetype') for i,c in chars.items()}:raise Stop('blocked')
        return remote
    access=auth['AccessToken']
    remote=None
    if not session.get('verified'):
        remote=verify(access)
        with LOCK:
            check()
            session['verified']=True
            persist()
    refresh=auth.get('RefreshToken','')
    if (_jwt_exp(access) or 0)<now+180 or (refresh and 0<(_jwt_exp(refresh) or 0)-now<360):
        if now<session.get('renew_after',0):
            if (_jwt_exp(access) or 0)<=now:return False
        elif not refresh or (_jwt_exp(refresh) or now+1)<=now:
            if (_jwt_exp(access) or 0)<=now:raise Stop('expired')
        else:
            data=fetch(AUTH_REFRESH_URL,refresh)
            data.setdefault('Sub',sub)
            data.setdefault('RefreshToken',refresh)
            if data['Sub']!=sub:raise Stop('blocked')
            updated=validate(data)
            if updated['AccessToken']==access:raise Stop('wait')
            with LOCK:
                check()
                session['auth']=updated
                session['renew_after']=now+300
                persist()
                access=updated['AccessToken']
                remote=None
    current,_=merged(chars,w)
    hour=datetime.now().replace(minute=0,second=0,microsecond=0).timestamp()
    deadlines = {(cid, key): w.store_deadline(c['stores'].get(key))
                 for cid, c in current.items() for key in w.STORE_KEYS}
    due = [pair for pair, end in deadlines.items() if end <= now]
    first_due = now if due else min(deadlines.values(), default=now+3600)
    rotation_start = datetime.fromtimestamp(first_due).replace(minute=0,second=0,microsecond=0).timestamp()
    with LOCK:
        check()
        NEXT_SCAN = max(first_due, rotation_start+session['jitter'], session.get('scan_after',0))
    if now < NEXT_SCAN or not due:
        return resumed
    with LOCK:
        check()
        session['scan_after']=now+300
        persist()
        PROGRESS = {'done': 0, 'total': len(due)}
    if remote is None:remote=verify(access)
    names=w.load_json_safe(w.DUMP_DB_PATH).get('items',{})
    changes=[]
    for cid,key in due:
        arch=remote[cid]
        if changes and changes[-1][0]!=cid and game(snap)['game_running'] is not False:raise Stop('game')
        if not IDENT.fullmatch(cid) or not IDENT.fullmatch(arch):raise Stop('blocked')
        kind='credits' if key=='Armoury_Exchange' else 'marks'
        url=API_BASE+'/store/storefront/'+kind+'_store_'+arch+'?'+urlencode({'accountId':sub,'personal':'true','characterId':cid})
        result=fetch(url,access)
        store=decode(key,result,names)
        if w.store_deadline(store)<=time.time():raise Stop('wait')
        changes.append((cid,key,store))
        with LOCK:
            check()
            PROGRESS['done'] = len(changes)
        time.sleep(.25)
    if game(w.load_json_safe(w.SNAPSHOT_PATH))['game_running'] is not False:raise Stop('game')
    with LOCK:
        check()
        if w.profile_members(w.roster_snapshot(w.load_json_safe(w.SNAPSHOT_PATH)))!=session['members']:raise Stop('blocked')
        for cid,key,s in changes:session['stores'].setdefault(cid,{})[key]=s
        session['scan_after']=time.time()+300
        for cid,key,store in changes:
            deadlines[cid,key] = w.store_deadline(store)
        next_due = max(time.time(), min(deadlines.values()))
        next_hour = datetime.fromtimestamp(next_due).replace(minute=0,second=0,microsecond=0).timestamp()
        NEXT_SCAN = max(session['scan_after'], next_due, next_hour+session['jitter'])
        session['retry']=0
        persist()
        return True

def step(w,game):
    global STATUS,NEXT,PROGRESS,NEXT_SCAN
    active=SESSION
    try:return tick(w,game)
    except Exception as exc:
        with LOCK:
            if not active or SESSION is not active:return False
            code=exc.args[0] if isinstance(exc,Stop) else 'wait'
            STATUS=code
            if code in ('blocked','expired'):
                SESSION['stores']={}
                SESSION['auth']={}
                FILE.unlink(missing_ok=True)
            elif code=='wait':
                NEXT=time.time()+max(900,exc.args[1] if len(exc.args)>1 and isinstance(exc,Stop) else 0)
                active['retry']=NEXT
                persist()
            return code in ('blocked','expired','game')
    finally:
        with LOCK:
            PROGRESS = None
            if SESSION is None or STATUS in ('blocked', 'expired', 'game'):
                NEXT_SCAN = None

def monitor(state,w,game):
    while True:
        WAKE.wait(3)
        WAKE.clear()
        try:
            if SESSION and step(w,game):
                with state.run_lock:w.run_watch(silent_toast=True,automatic=STATUS=='on')
        except Exception:w.log('Optional link paused')

