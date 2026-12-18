import argparse
import ctypes
import threading
from contextlib import contextmanager
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timedelta



BASE_DIR = os.path.dirname(os.path.abspath(__file__))
from pathlib import Path
from weapon_rules import eligible_weapon, same_variant, comparison, resolve, check_weapon_dump, normalize as normalize_weapon_match, extract_mark

def resource(name):
    return (Path(BASE_DIR) / name).read_text(encoding="utf8")

APP_VERSION = "1.0.0"
LOCALES = ("de","fr","ru","zh","es","pt-BR","pl","ja","ko","it")

def locale_data():
    result = {}
    for code in LOCALES:
        try:
            data = json.loads(resource(f"locale-{code}.json"))
            if isinstance(data, dict):
                result[code] = data
        except (OSError, ValueError):
            continue
    return json.dumps(result, ensure_ascii=False).replace("<", r"\u003c")

DATA_DIR = Path(os.getenv("APPDATA") or Path.home()) / "Fatshark" / "Darktide"
SNAPSHOT_PATH = str(DATA_DIR / "account_snapshot.json")
DUMP_DB_PATH = os.path.join(BASE_DIR, "dump_db.json")
USER_DIR = Path(os.environ["LOCALAPPDATA"]) / "DarktideArsenal"
USER_DIR.mkdir(parents=True,exist_ok=True)
TARGETS_PATH = os.path.join(USER_DIR, "targets.json")

STATE_PATH = os.path.join(USER_DIR, "state.json")
HTML_OUT_PATH = os.path.join(USER_DIR, "Darktide_Magaza.html")
LOG_PATH = os.path.join(USER_DIR, "watcher.log")

CLASS_META = {
    "zealot":    ("Zealot", 1),
    "broker":    ("Hive Scum", 2),
    "dauntless": ("Sister", 3),
    "cryptic":   ("Skitarius", 4),
    "psyker":    ("Psyker", 5),
    "veteran":   ("Veteran", 6),
    "ogryn":     ("Ogryn", 7),
    "adamant":   ("Arbites", 8),
}


_scan_thread_lock = threading.RLock()

@contextmanager
def scan_lock(timeout_ms=120000):
    """Serialize panel and scheduled scans, including target-file updates."""
    with _scan_thread_lock:
        kernel = ctypes.windll.kernel32
        kernel.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel.CreateMutexW(None, False, "Local\\ArsenalLocalScan")
        if not handle:
            raise OSError("Tarama kilidi oluşturulamadı")
        try:
            result = kernel.WaitForSingleObject(ctypes.c_void_p(handle), timeout_ms)
            if result not in (0, 0x80):
                raise TimeoutError("Başka bir tarama sürüyor")
            try:
                yield
            finally:
                kernel.ReleaseMutex(ctypes.c_void_p(handle))
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        lines = []
        if os.path.exists(LOG_PATH):
            with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
        lines.append(f"[{ts}] {msg}\n")
        if len(lines) > 500:
            lines = lines[-200:]
        with open(LOG_PATH, "w", encoding="utf-8") as f:
            f.writelines(lines)
    except Exception:
        pass


def load_json_safe(path, fallback_bak=False):
    for p in ([path, path + ".bak"] if fallback_bak else [path]):
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                continue
    return {}


def save_json_atomic(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def profile_targets(profile):
    if profile == "primary":
        return TARGETS_PATH
    if not re.fullmatch("[a-f0-9]{32}", profile):
        raise ValueError("Invalid profile")
    return str(Path(TARGETS_PATH).parent / "profiles" / profile / "targets.json")


def profile_members(ids):
    return sorted({hashlib.sha256(cid.encode()).hexdigest() for cid in ids if isinstance(cid,str) and cid})


def select_profile(ids, legacy_ids):
    # Only opaque hashes are indexed. Never infer ownership from names or classes.
    index = Path(TARGETS_PATH).with_name("profiles.json")
    owners = json.loads(index.read_text(encoding="utf8")) if index.exists() else {}
    if not isinstance(owners,dict) or (index.exists() and not owners):
        raise ValueError("Invalid profile index")
    members = profile_members(ids)
    if not members:
        return ""
    before = owners.copy()
    if not owners:
        owners.update(dict.fromkeys(profile_members(legacy_ids) or members, "primary"))
    matches = {owners[k] for k in members if k in owners}
    if len(matches) > 1:
        return ""  # Mixed snapshot. Never merge or prune unrelated profiles.
    profile = next(iter(matches), members[0][:32])
    target = Path(profile_targets(profile))
    target.parent.mkdir(parents=True,exist_ok=True)
    owners.update(dict.fromkeys(members,profile))
    if owners != before:
        save_json_atomic(index,owners)
    return profile


def profile_snapshot(snapshot, state):
    chars = roster_snapshot(snapshot, state)
    return chars if profile_members(chars) == state.get("profile_members") else {}


def normalize_text(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


RULES = load_json_safe(DUMP_DB_PATH)
FAMILY_INDEX = {normalize_weapon_match(pattern): rule for rule in RULES.get("rules", [])
                for pattern in rule["patterns"]}


def weapon_pattern_matches(item_name, pattern, mark=""):
    low = normalize_weapon_match(item_name)
    pat = normalize_weapon_match(pattern)
    if not pat:
        return False
    family, _ = resolve(item_name, RULES)
    wanted = FAMILY_INDEX.get(pat)
    if wanted:
        if family is not wanted:
            return False
    elif not re.search(r"(?<!\w)" + re.escape(pat) + r"(?!\w)", low):
        return False
    if mark:
        mk = re.sub(r"^mk\s*", "", normalize_weapon_match(mark))
        if not mk or extract_mark(low) != mk:
            return False
    return True


def extract_curio_metrics(main_stat, power):
    ms = str(main_stat or "").lower()
    pct = 0
    sta = 0
    m_pct = re.search(r"\+?(\d+)\s*%", ms)
    if m_pct:
        pct = int(m_pct.group(1))
    m_sta = re.search(r"\+?(\d+)\s*(?:maximum\s*)?stamina", ms)
    if m_sta:
        sta = int(m_sta.group(1))
    kind = "other"
    if "toughness" in ms:
        kind = "toughness"
    elif "health" in ms:
        kind = "health"
    elif "stamina" in ms:
        kind = "stamina"
    elif "wound" in ms:
        kind = "wound"
    return {"kind": kind, "pct": pct, "stamina": sta, "power": int(power or 0)}


WALLET_KEYS = ("credits", "plasteel", "diamantine", "marks")


def account_balances(snap, state):
    """Accept complete, single-source accounts only. Never refresh dates on a store scan."""
    chars = set(roster_snapshot(snap))
    cached = state.get("account_balances")
    records = []
    if isinstance(cached,dict) and isinstance(cached.get("ids"),list) and any(
            isinstance(cid,str) and cid in chars for cid in cached["ids"]):
        records.append(cached)
    if snap.get("wallet_source") == "account":
        records.append({"at": snap.get("wallet_updated_at"), "values": snap.get("wallets"),
                        "ids": sorted(chars)})
    best = None
    for row in records:
        vals = row.get("values")
        try:
            when = datetime.strptime(row.get("at"), "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            continue
        if when > datetime.now() or not isinstance(vals,dict) or not all(
                type(vals.get(k)) is int and vals[k] >= 0 for k in WALLET_KEYS):
            continue
        if not best or row["at"] >= best["at"]:
            best = row
    if not best:
        return {}, ""
    state["account_balances"] = best
    return best["values"], best["at"]


def roll_value(value):
    if type(value) is str and value in ("60","61","62"):
        return int(value)
    return int(value) if type(value) in (int,float) and value in (60,61,62) else 0


def weapon_in_inventory(weapon_name, dump_stat, inv_weapons, min_dump_val=60, item_id=""):
    # The game mod and Web API can put the same name components in a different order.
    ds_low = str(dump_stat or "").strip().lower()
    for owned in inv_weapons or []:
        if not eligible_weapon(owned) or not owned.get("god_roll"):
            continue
        if roll_value(owned.get("dump_val")) < int(min_dump_val or 60):
            continue
        if str(owned.get("dump_stat") or "").strip().lower() != ds_low:
            continue
        if same_variant(weapon_name, item_id, owned):
            return True
    return False


def count_matching_owned_curios(rule, inv_curios):
    cnt = 0
    for cu in inv_curios or []:
        m = extract_curio_metrics(cu.get("main_stat", ""), cu.get("power", 0))
        if rule.get("stat_contains", "").lower() not in str(cu.get("main_stat", "")).lower():
            continue
        if rule.get("min_pct") and m["pct"] < int(rule["min_pct"]):
            continue
        if rule.get("min_stamina") and m["stamina"] < int(rule["min_stamina"]):
            continue
        if rule.get("min_power") and m["power"] < int(rule["min_power"]):
            continue
        cnt += 1
    return cnt


def inventory_is_fresh(character, now=None):
    """Only trust inventory snapshots obtained recently, never future timestamps."""
    try:
        stamp = datetime.strptime(character.get("inventory_updated_at", ""), "%Y-%m-%d %H:%M:%S")
        age = (now or datetime.now()) - stamp
        return timedelta(0) <= age <= timedelta(minutes=5)
    except (ValueError, TypeError, AttributeError):
        return False


def inventory_has_snapshot(character, field, now=None):
    """Use a dated last-known inventory, but reject missing or future snapshots."""
    try:
        stamp = datetime.strptime(character.get("inventory_updated_at", ""), "%Y-%m-%d %H:%M:%S")
        # Lua cjson encodes an empty inventory table as {}. A missing field is unknown.
        value = character.get(field)
        return (isinstance(value, list) or value == {}) and stamp <= (now or datetime.now())
    except (ValueError, TypeError, AttributeError):
        return False


STORE_KEYS = ("Armoury_Exchange", "Sire_Melk")


def store_deadline(store):
    import math
    if not isinstance(store, dict) or not (isinstance(store.get("gems"), list) or store.get("gems")=={}):
        return 0
    end = store.get("rotation_end")
    try:
        if end is None or end == "":
            return (datetime.strptime(store["scanned_hour"], "%Y-%m-%d %H") + timedelta(hours=1)).timestamp()
        try:
            value = float(end)
        except ValueError:
            value = datetime.fromisoformat(str(end).replace("Z", "+00:00")).timestamp()
        if value > 1e11:
            value /= 1000
        return value if math.isfinite(value) and 0 < value < 32503680000 else 0
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return 0


def in_character_order(characters, snapshot):
    roster = snapshot.get("roster") or {}
    order = roster.get("selection_order")
    if not isinstance(order, list):
        order = roster.get("ids")
    if not isinstance(order, list):
        return characters
    ordered = {cid: characters[cid] for cid in order if isinstance(cid, str) and cid in characters}
    ordered.update(characters)
    return ordered


def roster_snapshot(snap, state=None):
    chars = snap.get("characters") or {}
    roster = snap.get("roster") or {}
    ids = roster.get("ids")
    verified = (state or {}).get("web_roster") or {}
    if verified.get("at", "") > roster.get("updated_at", "") and verified.get("members"):
        return in_character_order(
            {cid: {**chars.get(cid, {}), "archetype": arch, "character_id": cid}
             for cid, arch in verified["members"].items()}, snap)
    if "roster" in snap:
        if not isinstance(ids,list) or not ids or not all(isinstance(k,str) and k in chars for k in ids):
            return {}
        return in_character_order({k: chars[k] for k in ids}, snap)
    return chars


def offer_key(cid, store, deadline, gem, occurrences):
    # Exclude changing UI fields (ownership, balance, NEW, target). Keep the roll itself.
    payload = json.dumps([cid, store, deadline, gem], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode()).hexdigest()[:32]
    ordinal = occurrences.get(digest, 0)
    occurrences[digest] = ordinal + 1
    return f"{digest}-{ordinal}"


def offer_badges(state, cid, key, store, end):
    # Only compare successful reads of the same character and shop.
    history = state.setdefault("seen_offers", {})
    slot = str(cid) + "/" + key
    old = history.get(slot)
    def identity(g):
        values = [g.get("item_id") or g.get("name"), *[g.get(k) for k in
                  ("type","main_stat","power","dump_stat","dump_val","price","currency","stats","perks","blessings")]]
        return hashlib.sha256(json.dumps(values,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:20]
    ids = [identity(g) for g in store.get("gems") or []]
    same = old and old["end"] == end
    seen = set(old["seen"]) if same else set()
    new = set(ids) - set(old["ids"]) - seen if old else set()
    history[slot] = {"ids": ids, "seen": sorted(seen.union(ids)), "end": end}
    return [i in new for i in ids]


def record_unknowns(db, chars):
    path = Path(STATE_PATH).with_name("unknown-weapons.json")
    old = load_json_safe(str(path))
    records = {k:v for k,v in old.items() if k not in db.get("items",{}) and k not in db.get("auxiliary",{})}
    def check(item):
        key = str(item.get("item_id") or "")
        if not re.fullmatch(r"content/items/weapons/player/(?:melee/|ranged/)?(?!bot_|test_)[a-z0-9_]+",key):
            return
        if key in db.get("items",{}) or key in db.get("auxiliary",{}):
            return
        records.setdefault(key, {"first_seen":datetime.now().date().isoformat()})
    for c in chars:
        for item in c.get("inventory_weapons") or []:
            if eligible_weapon(item):
                check(item)
        for store in (c.get("stores") or {}).values():
            for item in store.get("gems") or []:
                if item.get("type")=="GOD_ROLL":
                    check(item)
            for key in store.get("weapon_ids") or []:
                check({"item_id":key})
    if old != records:
        save_json_atomic(str(path),records)
    return len(records)


def curio_target_progress(targets, snap_chars):
    """Return counts from the last dated snapshot, never from a missing inventory."""
    chars = {}
    for character in (snap_chars or {}).values():
        if isinstance(character, dict):
            chars.setdefault(str(character.get("archetype") or "").lower(), []).append(character)
    out = []
    for rule in targets.get("curios") or []:
        matches = chars.get(str(rule.get("archetype") or "").lower(), [])
        valid = bool(matches) and all(inventory_has_snapshot(c, "inventory_curios") for c in matches)
        interim = 0
        if valid and (rule.get("stat_contains"),rule.get("min_pct")) in (("toughness",17),("health",21)):
            relaxed = dict(rule, min_pct=rule["min_pct"]-1)
            quota = int(rule.get("max_owned_count") or 1)
            # Compare guaranteed slot coverage, never pool inventory across characters.
            def coverage(r):
                return min(quota, min(count_matching_owned_curios(r, c["inventory_curios"]) for c in matches))
            interim = coverage(relaxed) - coverage(rule)
        out.append({
            "interim": interim,
            "rule": {k: rule.get(k) for k in ("archetype", "stat_contains", "min_pct", "min_stamina", "min_power", "max_owned_count")},
            "count": min(count_matching_owned_curios(rule, c["inventory_curios"]) for c in matches) if valid else None,
            "updated_at": min(c["inventory_updated_at"] for c in matches) if valid else "",
            "character_count": len(matches),
        })
    return out


def auto_prune_completed_targets(targets, snap_chars, target_path=None, roster_stamp=None):
    """Remove weapon/curio targets already fulfilled in the operative's latest in-game inventory."""
    def confirmed(c,field):
        if not inventory_has_snapshot(c,field):
            return False
        if roster_stamp:
            try:
                # Never prune from an earlier login while the mod is filling a new roster.
                stamp = datetime.strptime(roster_stamp,"%Y-%m-%d %H:%M:%S")
                return stamp <= datetime.strptime(c["inventory_updated_at"],"%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError):
                return False
        return inventory_is_fresh(c)

    by_arch = {}
    for c in (snap_chars or {}).values():
        if not isinstance(c, dict):
            continue
        arch = str(c.get("archetype") or "").lower()
        if arch:
            by_arch.setdefault(arch, []).append(c)

    removed = []
    kept_weapons = []
    for t in targets.get("weapons") or []:
        arch = str(t.get("archetype") or "").lower()
        characters = by_arch.get(arch, [])
        if characters and all(confirmed(c, "inventory_weapons") for c in characters):
            allowed = [str(d).strip().lower() for d in (t.get("dumps") or [])]
            owned = all(any(
                eligible_weapon(ow) and ow.get("god_roll") and roll_value(ow.get("dump_val"))
                and (not str(ow.get("item_id") or "").startswith("content/items/weapons/player/") or ow["item_id"] in RULES.get("items",{}))
                and str(ow.get("dump_stat") or "").strip().lower() in allowed
                and weapon_pattern_matches(ow.get("name", ""), t.get("name_contains", ""), t.get("mark_contains", ""))
                for ow in c["inventory_weapons"]
            ) for c in characters)
            if owned:
                removed.append(f"{arch}:{t.get('name_contains')}")
                continue
        kept_weapons.append(t)

    kept_curios = []
    for t in targets.get("curios") or []:
        arch = str(t.get("archetype") or "").lower()
        characters = by_arch.get(arch, [])
        if characters and all(confirmed(c, "inventory_curios") for c in characters):
            max_own = int(t.get("max_owned_count") or 1)
            if all(count_matching_owned_curios(t, c["inventory_curios"]) >= max_own for c in characters):
                removed.append(f"{arch}:curio:{t.get('stat_contains')}")
                continue
        kept_curios.append(t)

    if removed:
        targets["weapons"] = kept_weapons
        targets["curios"] = kept_curios
        save_json_atomic(target_path or TARGETS_PATH, targets)
        log(f"Auto-pruned {len(removed)} completed targets: {', '.join(removed)}")
    return targets, removed


def match_weapon_target(arch, name, dump_stat, targets, inv_weapons, item_id=""):
    ds_low = str(dump_stat or "").strip().lower()
    for t in targets.get("weapons", []):
        if t.get("archetype") != arch:
            continue
        if not weapon_pattern_matches(name, t.get("name_contains", ""), t.get("mark_contains", "")):
            continue
        allowed = [d.lower() for d in t.get("dumps", [])]
        if ds_low not in allowed:
            continue
        if weapon_in_inventory(name, dump_stat, inv_weapons, item_id=item_id):
            return "owned", "✓ Envanterde Var"
        return "target", t.get("note", "Hedef Eşya")
    return None, None


def normalize_stamina_targets(targets):
    """Collapse legacy +3 presets per class without reducing the requested count."""
    rows = targets.get("curios") or []
    normalized, seen = [], {}
    for row in rows:
        if row.get("stat_contains") != "stamina" or row.get("min_stamina") != 3:
            normalized.append(row)
            continue
        item = dict(row)
        item.pop("min_power", None)
        if item.get("note") in (None, "", "Curio Hedefi", "Build Curio (+3 Sta 78+)", "+3 Sta 78+ Upgrade", "+3 Sta 78+", "+3 Sta 76+"):
            item["note"] = "+3 Stamina"
        arch = item.get("archetype")
        if arch in seen:
            previous = seen[arch]
            previous["max_owned_count"] = max(previous.get("max_owned_count", 1), item.get("max_owned_count", 1))
            if previous["note"] == "+3 Stamina":
                previous["note"] = item["note"]
        else:
            seen[arch] = item
            normalized.append(item)
    if normalized == rows:
        return False
    targets["curios"] = normalized
    return True


def match_curio_target(arch, main_stat, power, targets, inv_curios):
    ms_low = str(main_stat or "").lower()
    m = extract_curio_metrics(main_stat, power)
    for t in targets.get("curios", []):
        if t.get("archetype") != arch:
            continue
        if t.get("stat_contains", "").lower() not in ms_low:
            continue
        if t.get("min_pct") and m["pct"] < int(t["min_pct"]):
            continue
        if t.get("min_stamina") and m["stamina"] < int(t["min_stamina"]):
            continue
        if t.get("min_power") and m["power"] < int(t["min_power"]):
            continue
        max_own = int(t.get("max_owned_count") or 99)
        owned_cnt = count_matching_owned_curios(t, inv_curios)
        if owned_cnt >= max_own:
            return "owned", f"✓ Envanterde ({owned_cnt}/{max_own})"
        return "target", t.get("note", "Curio Hedefi")
    return None, None


def is_max_cap_curio(main_stat, power):
    m = extract_curio_metrics(main_stat, power)
    if m["kind"] == "toughness" and m["pct"] >= 17:
        return True, "Max Cap %17"
    if m["kind"] == "health" and m["pct"] >= 21:
        return True, "Max Cap %21"
    # Patch 1.11.4 fixed the Stamina discrepancy. Power limits belong to targets only.
    if m["kind"] == "stamina":
        if m["stamina"] == 3:
            return True, "Maksimum +3 Stamina"
        if m["stamina"] not in (1, 2):
            return False, "Stamina doğrulanamadı"
    return False, "Standart Curio"


def interim_curio(main_stat, power, inventory, arch=None, targets=None):
    metrics = extract_curio_metrics(main_stat, power)
    kind = metrics["kind"]
    cap = {"toughness": 17, "health": 21}.get(kind)
    if not cap or metrics["pct"] != cap - 1:
        return None
    # Count substitutes only for the suggestion, never for progress or completion.
    needed = max((int(t.get("max_owned_count") or 1)
                  for t in (targets or {}).get("curios", [])
                  if t.get("archetype") == arch and t.get("stat_contains", "").lower() == kind
                  and int(t.get("min_pct") or 0) == cap), default=1)
    if count_matching_owned_curios({"stat_contains": kind, "min_pct": cap - 1}, inventory) >= needed:
        return "dim", "✓ Envanterde Var"
    return "near", f"%{cap} gelene kadar"


def compute_star_info(kind, dump_val=0, is_max_cap=False, power=0):
    """Exact port of installed GodRolls mod star tiers:
    Weapons: 60% -> 1 star, 61% -> 3 stars (Nadir), 62% -> 5 stars (Asiri Nadir).
    Curios:  Max Cap or Base Power >= 78 -> 1 star.
    """
    if kind == "Silah":
        dv = roll_value(dump_val)
        if dv >= 62:
            return 5, "★★★★★", "Aşırı Nadir God Roll (Dump %62 • 382)"
        if dv == 61:
            return 3, "★★★", "Nadir God Roll (Dump %61 • 381)"
        if dv == 60:
            return 1, "★", "God Roll (Dump %60 • 380)"
        return 0, "", ""
    if kind == "Curio":
        if is_max_cap or int(power or 0) >= 78:
            return 1, "★", "God Roll Curio (Max Cap / Base 78+)"
        return 0, "", ""
    return 0, "", ""


def missing_funds(price, currency, store_label, wallets):
    key = str(currency or "").lower() or {"Sire_Melk":"marks", "Armoury_Exchange":"credits"}.get(store_label)
    if key not in ("marks","credits") or not str(price).isascii() or not str(price).isdigit():
        return 0
    balance = wallets.get(key)
    return max(0, int(price) - balance) if type(balance) is int and balance >= 0 else 0


def format_price(price, currency, store_label):
    if price is None or isinstance(price,bool):
        return "—"
    try:
        p = int(price)
        if p < 0: return "—"
    except Exception:
        return "—"
    cur = str(currency or "").lower()
    if cur == "marks" or store_label == "Sire_Melk":
        return f"{p:,} Ingots"
    return f"{p:,} Dockets"


def format_short_stat(main_stat, power):
    s = str(main_stat or "")
    s = s.replace("Maximum ", "")
    return f"{s} ({int(power)})" if power else (s or "—")


# Class families are supplemented by inventory and actual store offers.
CLASS_WEAPON_FAMILIES = {
    "dauntless": "novitiate blade and shield|novitiate blade|mace of the righteous|penitent eviscerator|condemnor stakethrower|hand flamer",
    "cryptic": "paired transonic blades|mechanicus power sword|arc maul|galvanic rifle|arc rifle|phosphor blast pistol|power falchion",
    "broker": "improvised shivs|crowbar|bone saw|dual stub pistols|dual autopistols|needle pistol",
    "adamant": "shock maul & suppression shield|arbites shock maul|shotpistol|exterminator shotgun",
    "ogryn": "battle maul & slab shield|pickaxe|bully club|power maul|cleaver|latrine shovel|kickback|rumbler|twin-linked heavy stubber|ripper gun|grenadier gauntlet",
    "psyker": "blaze force greatsword|blaze force sword|inferno force staff|voidstrike force staff",
    "zealot": "heavy eviscerator|relic blade|purgation flamer|thunder hammer|indignatus crusher",
    "veteran": "sapper shovel|power sword|helbore lasgun|plasma gun",
}


def build_weapon_catalog(dump_db, characters=()):
    allowed = {pattern: {arch} for arch, families in CLASS_WEAPON_FAMILIES.items() for pattern in families.split("|")}

    for character in characters:
        arch = character.get("archetype") or character.get("id")
        if arch not in CLASS_META:
            continue
        names = [
            item.get("name", "") for item in character.get("inventory_weapons") or ()
            if eligible_weapon(item)
        ]
        names.extend(item.get("name", "") for item in character.get("items") or () if item.get("kind") == "Silah")
        for store in (character.get("stores") or {}).values():
            names.extend(dump_db.get("items", {}).get(item.get("item_id"), item.get("name", "")) for item in store.get("gems") or () if item.get("type") == "GOD_ROLL")
        for name in names:
            rule, _ = resolve(name, dump_db)
            if rule:
                allowed.setdefault(rule["patterns"][0], set()).add(arch)
    for arch, patterns in {
        "ogryn": ["cruncher","thugshot","heavy stubber","slab shield"],
        "psyker": ["voidblast force staff","electrokinetic force staff"],
        "zealot": ["crusher"], "broker": ["shivs"], "adamant": ["suppression shield","riot shield"],
        "veteran": ["meltagun"], "dauntless": ["meltagun"], "cryptic": ["plasma gun"]
    }.items():
        for pat in patterns:
            allowed.setdefault(pat, set()).add(arch)
    cat = []
    seen = set()
    for rule in dump_db.get("rules", []):
        pats = rule.get("patterns") or []
        if not pats:
            continue
        pat = pats[0]
        if pat in seen:
            continue
        seen.add(pat)
        label = " ".join(w.capitalize() if w not in ("of", "the", "and", "&") else w for w in pat.split())
        label = label.replace("Devil's", "Devil's").replace("Brunt's", "Brunt's")
        cat.append({
            "pattern": pat,
            "marks": {m: r["dumps"] for r in dump_db.get("mark_rules", [])
                      if pat in r["patterns"] for m in r["marks"]},
            "label": label,
            "dumps": rule.get("dumps") or ["Mobility"],
            "classes": sorted(allowed.get(pat, ())),
        })
    cat.sort(key=lambda x: x["label"].lower())
    return cat


def build_offline_html(payload):
    esc = html.escape
    targets = payload["targets"]
    classes = payload["classes"]
    wallets = payload["wallets"]
    def balance(key):
        v = wallets.get(key)
        return f"{int(v):,}" if isinstance(v,(int,float)) else "—"
    meta = payload["meta"]
    targets_cfg = payload.get("targets_config") or {"weapons": [], "curios": []}
    weapon_catalog = payload.get("weapon_catalog") or []

    def fmt_k(val):
        try:
            v = int(val)
            return f"{v // 1000}k" if v >= 10000 else f"{v:,}"
        except Exception:
            return "0"

    scan_json = json.dumps({
        "profile": meta.get("profile",""), "version": APP_VERSION,
        "classes": classes,
        "targets": targets,
        "config": targets_cfg,
        "catalog": weapon_catalog,
        "curio_progress": payload.get("curio_progress") or [],
        "coverage": payload.get("coverage", {}),
        "auto_scan": meta.get("auto_scan", ""),
        "auto_matches": meta.get("auto_matches", False),
    }, ensure_ascii=False).replace("<", "\\u003c")
    source_badge_cls = "src-ok" if meta["source_code"] in ("MOD", "WEB_API") and not meta.get("warning") else "src-warn"
    scan_fresh = meta["source_code"] in ("MOD", "WEB_API") and not meta.get("warning")
    active_target_cfg_count = len(targets_cfg.get("weapons") or []) + len(targets_cfg.get("curios") or [])

    if targets:
        buy_section_html = f"""
  <section class="panel panel-target">
    <div class="panel-head target-head">
      <div class="head-left">
        <span class="ind ind-gold"></span>
        <h2>Hedef Eşleşmeleri</h2>
        <span class="count-tag count-gold">{len(targets)}</span>
      </div>
      <span class="head-hint">Satıra tıklayarak 5 stat dağılımını görebilirsin</span>
    </div>
    <div class="tbl-wrap">
      <table>
        <colgroup>
          <col style="width:155px" />
          <col style="width:86px" />
          <col />
          <col style="width:175px" />
          <col style="width:150px" />
          <col style="width:142px" />
        </colgroup>
        <thead>
          <tr>
            <th>Sınıf</th>
            <th>Mağaza</th>
            <th>Eşya</th>
            <th title="Dump: silahın düşük tutulan özelliği. Curio için ana özellik gösterilir.">Dump / Ana Stat <span class="header-info" aria-label="Dump, silahın düşük tutulan özelliğidir; curio için ana özellik gösterilir." tabindex="0">ⓘ</span></th>
            <th class="right">Fiyat</th>
            <th class="right">Neden Alınır?</th>
          </tr>
        </thead>
        <tbody id="buy-tbody"></tbody>
      </table>
    </div>
  </section>"""
    else:
        buy_section_html = """
  <section class="panel target-empty-bar">
    <div class="head-left">
      <span class="ind ind-muted"></span>
      <span class="te-title">Hedef Eşleşmeleri:</span>
      <span class="muted">Bu rotasyonda hedefinle eşleşen yeni parça yok.</span>
    </div>
    <span class="head-hint">Eşleşme olduğunda bildirim alırsın.</span>
  </section>"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Darktide Arsenal &mdash; {esc(meta["hour_label"])}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A//www.w3.org/2000/svg%22%20viewBox%3D%220%200%2064%2064%22%3E%3Crect%20width%3D%2264%22%20height%3D%2264%22%20rx%3D%2212%22%20fill%3D%22%2310151e%22/%3E%3Cpolygon%20fill%3D%22%23f3c761%22%20points%3D%227%2C51%2029%2C10%2035%2C10%2031%2C22%2016%2C51%22/%3E%3Cpolygon%20fill%3D%22%23d59536%22%20points%3D%2235%2C10%2057%2C51%2047%2C51%2031%2C22%22/%3E%3Cpolygon%20fill%3D%22%23ffe8a3%22%20points%3D%2232%2C30%2040%2C43%2032%2C40%2024%2C43%22/%3E%3Cpolygon%20fill%3D%22%23eab24a%22%20points%3D%2224%2C48%2032%2C45%2040%2C48%2032%2C54%22/%3E%3C/svg%3E" />
<style>
  :root {{
    --bg: #090b0e;
    --panel: #101318;
    --panel-alt: #0d1015;
    --elev: #151922;
    --border: #1f2530;
    --border-hi: #30394a;
    --text: #e6ebf2;
    --muted: #8892a4;
    --dim: #586172;
    --gold: #e2b346;
    --gold-bg: rgba(226, 179, 70, 0.10);
    --gold-bd: rgba(226, 179, 70, 0.36);
    --red: #e05a5a;
    --red-bg: rgba(224, 90, 90, 0.09);
    --red-bd: rgba(224, 90, 90, 0.34);
    --blue: #4ca3dd;
    --blue-bg: rgba(76, 163, 221, 0.09);
    --blue-bd: rgba(76, 163, 221, 0.34);
    --green: #3fb950;
    --green-bg: rgba(63, 185, 80, 0.10);
    --green-bd: rgba(63, 185, 80, 0.34);
    --mono: "Cascadia Mono", Consolas, ui-monospace, monospace;
  }}
  * {{ box-sizing: border-box; }}
  html {{
    color-scheme: dark;
    cursor: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'%3E%3Cpath d='M3 2l14 9.5-5.8 1.5-2.7 5.8L3 2z' fill='%230d1015' stroke='%23e2b346' stroke-width='1.5' stroke-linejoin='round'/%3E%3Cpath d='M5.5 5.2l7.6 5.2-3.2.8-1.5 3.2-2.9-9.2z' fill='%23e2b346' fill-opacity='0.28'/%3E%3Ccircle cx='3.5' cy='2.8' r='1.1' fill='%23ffe39a'/%3E%3C/svg%3E") 3 2, default;
  }}
  a, button, label, select, summary, tr.row-click, input[type="checkbox"] {{
    cursor: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='6.5' fill='rgba(9,11,14,0.45)' stroke='%23e2b346' stroke-width='1.4'/%3E%3Cpath d='M12 2v4.5M12 17.5V22M2 12h4.5M17.5 12H22' stroke='%23e2b346' stroke-width='1.5' stroke-linecap='round'/%3E%3Ccircle cx='12' cy='12' r='1.7' fill='%23ffe39a'/%3E%3C/svg%3E") 12 12, pointer !important;
  }}
  input[type="text"], input[type="search"], textarea {{ cursor: text; }}
  body {{
    margin: 0;
    padding: 0 0 48px;
    background-color: var(--bg);
    color: var(--text);
    font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
    font-size: 13.5px;
    line-height: 1.45;
    -webkit-font-smoothing: antialiased;
    overflow-x: hidden;
  }}

  /* Embossed Dark Gothic Stone Wallpaper Layer + Soft Feathered Mask (Zero Hard Seam) */
  .bg-wall-wrap {{
    position: fixed; inset: 0; z-index: -2; pointer-events: none;
  }}
  .bg-wallpaper {{
    position: absolute; inset: 0;
    background-color: #090b0e;
    background-image:
      radial-gradient(ellipse 980px 520px at 50% 0%, rgba(226, 179, 70, 0.055), transparent 72%),
      radial-gradient(ellipse 100% 100% at 50% 50%, rgba(9, 11, 14, 0.42) 0%, rgba(9, 11, 14, 0.80) 100%),
      url("assets/bg_wallpaper.jpg");
    background-size: auto, auto, 420px 420px;
    background-repeat: no-repeat, no-repeat, repeat;
    background-position: center top, center center, center top;
  }}
  /* Cursor-Lit Embossed Stone & Bronze Highlight Layer (smoothly fades out near outer cathedral edges) */
  .bg-wallpaper-lit {{
    position: absolute; inset: 0;
    background-image:
      radial-gradient(270px circle at var(--wx, -500px) var(--wy, -500px), rgba(226, 179, 70, 0.13), transparent 72%),
      url("assets/bg_wallpaper.jpg");
    background-size: auto, 420px 420px;
    background-repeat: no-repeat, repeat;
    background-position: center center, center top;
    filter: brightness(2.05) sepia(0.32) saturate(1.50) contrast(1.10);
    opacity: var(--wop, 0);
    -webkit-mask-image: radial-gradient(290px circle at var(--wx, -500px) var(--wy, -500px), rgba(0,0,0,1) 0%, rgba(0,0,0,0.40) 44%, transparent 74%);
    mask-image: radial-gradient(290px circle at var(--wx, -500px) var(--wy, -500px), rgba(0,0,0,1) 0%, rgba(0,0,0,0.40) 44%, transparent 74%);
    will-change: opacity, -webkit-mask-image, mask-image;
  }}
  /* Soft horizontal feather on widescreen (no hard clip-path seam anywhere!) */
  @media (min-width: 1640px) {{
    .bg-wall-wrap {{
      -webkit-mask-image: linear-gradient(to right, transparent 0%, transparent 9%, rgba(0,0,0,0.35) 14%, #000 22%, #000 78%, rgba(0,0,0,0.35) 86%, transparent 91%, transparent 100%);
      mask-image: linear-gradient(to right, transparent 0%, transparent 9%, rgba(0,0,0,0.35) 14%, #000 22%, #000 78%, rgba(0,0,0,0.35) 86%, transparent 91%, transparent 100%);
    }}
  }}
  .btn-icon {{ padding: 6px 8px; min-width: 32px; }}
  .btn-icon svg {{ width: 14px; height: 14px; display: block; }}

  /* Interactive Canvas Layers (GLSL Live Art Flanks + Foreground Cursor Trail) */
  .gl-flank {{
    display: none; position: fixed; top: 56px; bottom: 0;
    width: calc((100vw - 1480px) / 2 + 64px);
    min-width: 130px; max-width: 420px;
    pointer-events: none; z-index: 0; overflow: hidden; user-select: none;
  }}
  .gl-flank-left {{ left: 0; }}
  .gl-flank-right {{ right: 0; }}
  .gl-flank canvas {{ width: 100%; height: 100%; display: block; }}
  @media (min-width: 1640px) {{ .gl-flank {{ display: block; }} }}

  #fx-canvas {{
    position: fixed; inset: 0; width: 100vw; height: 100vh;
    pointer-events: none; z-index: 9999;
  }}

  /* Minimal Vertical Side Telemetry Captions (Widescreen only) */
  .side-caption {{
    display: none; position: fixed; bottom: 24px; z-index: 1; pointer-events: none; user-select: none;
    font-family: var(--mono); font-size: 9.5px; font-weight: 600;
    letter-spacing: 0.24em; text-transform: uppercase; color: rgba(226, 179, 70, 0.44);
    text-shadow: 0 1px 8px rgba(0, 0, 0, 0.95);
    writing-mode: vertical-rl; text-orientation: mixed;
  }}
  .cap-left {{ left: 14px; transform: rotate(180deg); }}
  .cap-right {{ right: 14px; }}
  @media (min-width: 1640px) {{ .side-caption {{ display: block; }} }}

  @keyframes panelIn {{
    from {{ opacity: 0; transform: translate3d(0, 8px, 0); }}
    to   {{ opacity: 1; transform: translate3d(0, 0, 0); }}
  }}
  @keyframes barFill {{
    from {{ transform: scaleX(0); }}
    to   {{ transform: scaleX(1); }}
  }}
  @keyframes drawerIn {{
    from {{ opacity: 0; transform: translateY(-4px); }}
    to   {{ opacity: 1; transform: translateY(0); }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    #fx-canvas {{ display: none !important; }}
  }}

  /* Topbar Scroll Progress Line */
  .scroll-progress {{
    position: absolute; left: 0; bottom: -1px; height: 2px; width: 0%;
    background: linear-gradient(90deg, rgba(226, 179, 70, 0.35), var(--gold), #ffe08a);
    box-shadow: 0 0 8px rgba(226, 179, 70, 0.55);
    pointer-events: none; transition: width 0.06s linear;
  }}

  /* Sticky Top Command Bar */
  .topbar {{
    position: sticky; top: 0; z-index: 50;
    background: rgba(9, 11, 14, 0.94);
    border-bottom: 1px solid var(--border);
  }}
  .topbar-inner {{
    max-width: 1480px; margin: 0 auto; padding: 11px 22px;
    display: grid; grid-template-columns: minmax(0, 1fr) fit-content(65%);
    align-items: center; gap: 14px;
  }}
  .brand {{ display: flex; align-items: center; gap: 12px; min-width: 0; }}
  .brand > div {{ min-width: 0; overflow-wrap: anywhere; }}
  .brand-logo {{
    width: 32px; height: 32px; flex-shrink: 0; display: block;
  }}
  .brand-title-row {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  h1 {{
    margin: 0; font-size: 15px; font-weight: 700; letter-spacing: 0.06em;
    text-transform: uppercase; color: var(--text);
  }}
  .rot-chip {{
    font-family: var(--mono); font-size: 11.5px; font-variant-numeric: tabular-nums;
    padding: 2px 8px; border-radius: 4px;
    background: var(--panel); border: 1px solid var(--border); color: var(--muted);
  }}
  .rot-chip b {{ color: var(--text); font-weight: 600; }}
  .auto-scan-notice {{ font-size: 11px; font-weight: 600; color: var(--green); white-space: nowrap; }}
  .brand-meta {{
    margin-top: 2px; font-size: 11.5px; color: var(--muted);
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  }}
  .scan-state {{ display: inline-flex; align-items: center; gap: 5px; }}
  .scan-state-dot {{ width: 6px; height: 6px; border-radius: 50%; background: var(--gold); flex: 0 0 auto; }}
  .scan-state-dot.ok {{ background: #4ac365; }}
  .src-ok {{ color: var(--gold); font-weight: 600; }}
  .src-warn {{ color: var(--red); font-weight: 600; }}
  .mod-live {{ color: var(--green); font-weight: 600; }}
  .status-warning {{ color: var(--gold); }}
  .inventory-details {{ border-top: 1px solid var(--border); padding-top: 9px; font-size: 11px; color: var(--muted); }}
  .inventory-details summary {{ cursor: pointer; color: var(--text); }}
  .inventory-row {{ display: flex; justify-content: space-between; gap: 8px; padding: 5px 0; border-bottom: 1px solid var(--border); }}
  .inventory-row span:last-child {{ text-align: right; }}

  .top-actions .coffee-link {{display:inline-flex;align-items:center;gap:7px;color:#d4be91;padding:6px 10px;text-decoration:none;font-size:12px;white-space:nowrap;border:1px solid #594828;border-radius:5px;background:#191914}}
  .top-actions .coffee-link:hover,.top-actions .coffee-link:focus-visible {{color:var(--gold);border-color:#b28b40}}
  @media(max-width:1320px) {{ .top-actions .coffee-link span {{display:none}} .top-actions .coffee-link {{padding:6px 8px}} }}
  .top-actions {{ display: flex; align-items: center; justify-content: flex-end; gap: 8px; flex-wrap: wrap; min-width: 0; }}
  @media(max-width:1020px) {{
    .topbar-inner {{ grid-template-columns: minmax(0, 1fr); row-gap: 10px; }}
    .top-actions {{ justify-content: flex-start; }}
  }}

  /* Status chips & Buttons */
  .chip-btn {{
    appearance: none; font-family: inherit; font-size: 12px; font-weight: 500;
    display: inline-flex; align-items: center; gap: 7px;
    padding: 6px 10px; border-radius: 5px; cursor: pointer;
    background: var(--panel); border: 1px solid var(--border); color: var(--muted);
    transition: border-color 0.14s, color 0.14s, background 0.14s;
  }}
  .chip-btn:hover {{ border-color: var(--border-hi); color: var(--text); background: var(--elev); }}
  .chip-btn.st-ok {{ border-color: var(--green-bd); color: var(--text); }}
  .chip-btn.st-warn {{ border-color: var(--gold-bd); color: var(--gold); }}
  .chip-btn.st-err {{ border-color: var(--red-bd); color: var(--red); }}

  .ind {{ width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; }}
  .ind-green {{ background: var(--green); }}
  .ind-gold {{ background: var(--gold); }}
  .ind-red {{ background: var(--red); }}
  .ind-muted {{ background: var(--dim); }}

  .btn {{
    appearance: none; font-family: inherit; font-size: 12.5px; font-weight: 500;
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    padding: 6px 12px; border-radius: 5px; cursor: pointer;
    background: var(--elev); border: 1px solid var(--border); color: var(--text);
    transition: border-color 0.14s, background 0.14s, opacity 0.14s;
  }}
  .btn:hover {{ border-color: var(--border-hi); background: #1c222e; }}
  .btn:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  .btn-gold {{
    background: var(--gold-bg); border-color: var(--gold-bd); color: var(--gold); font-weight: 600;
  }}
  .btn-gold:hover {{ background: rgba(226, 179, 70, 0.18); border-color: var(--gold); }}
  .btn-green {{
    background: var(--green-bg); border-color: var(--green-bd); color: var(--green); font-weight: 600;
  }}
  .btn-green:hover {{ background: rgba(63, 185, 80, 0.18); border-color: var(--green); }}
  .btn-danger {{
    background: var(--red-bg); border-color: var(--red-bd); color: var(--red);
    padding: 3px 9px; font-size: 11.5px;
  }}
  .btn-danger:hover {{ background: rgba(224, 90, 90, 0.20); border-color: var(--red); }}

  .count-tag {{
    font-family: var(--mono); font-size: 11px; font-weight: 600; font-variant-numeric: tabular-nums;
    padding: 1px 6px; border-radius: 3px; background: var(--panel-alt); border: 1px solid var(--border); color: var(--muted);
  }}
  .count-gold {{ background: rgba(226, 179, 70, 0.14); border-color: var(--gold-bd); color: var(--gold); }}

  /* Main Container & 2-Column Tactical Cockpit */
  .wrap {{ position: relative; z-index: 2; max-width: 1480px; margin: 0 auto; padding: 18px 22px 0; display: flex; flex-direction: column; gap: 14px; }}
  .cockpit-grid {{
    display: grid; grid-template-columns: minmax(0, 1fr) 344px; gap: 16px; align-items: start;
  }}
  .cockpit-main {{ display: flex; flex-direction: column; gap: 14px; min-width: 0; }}
  .side-dock {{
    position: sticky; top: 72px;
    display: flex; flex-direction: column; gap: 14px;
    max-height: calc(100vh - 90px); overflow-y: auto;
    scrollbar-width: thin; scrollbar-color: #2a3140 transparent;
  }}
  /* Dock cards must keep their natural height inside the scrolling sidebar. */
  .side-dock > .panel {{ flex: 0 0 auto; }}
  #dock-inspector .dock-body {{ gap: 9px; }}
  [data-rarity="1"] {{ --rarity-rgb: 181,190,203; }}
  [data-rarity="2"] {{ --rarity-rgb: 107,202,142; }}
  [data-rarity="3"] {{ --rarity-rgb: 99,171,245; }}
  [data-rarity="4"] {{ --rarity-rgb: 185,133,234; }}
  [data-rarity="5"] {{ --rarity-rgb: 242,156,76; }}
  #dock-inspector .panel-head {{ flex-wrap:wrap; gap:6px; }}
  #dock-inspector[data-rarity] .dock-body, tr.detail-row[data-rarity] td {{
    background: linear-gradient(160deg, rgba(var(--rarity-rgb),.135), rgba(var(--rarity-rgb),.034) 105px, transparent 235px), #10131a;
    border-top: 1px solid rgba(var(--rarity-rgb),.35);
  }}
  .rarity-tag {{
    display:inline-flex; align-items:center; gap:6px; flex:none; padding:2px 7px;
    color:color-mix(in srgb, rgb(var(--rarity-rgb)) 80%,white);
    font-size:11px; font-weight:600; line-height:1.25; border-radius:4px;
    background:rgba(var(--rarity-rgb),.095); border:1px solid rgba(var(--rarity-rgb),.32);
  }}
  .rarity-diamond {{
    display:inline-block; width:6px; height:6px; transform:rotate(45deg);
    margin:0 7px 1px 2px; vertical-align:middle; background:rgb(var(--rarity-rgb));
  }}
  .inventory-row .stat-up {{ color:#86ce9f; }}
  .inventory-row .stat-down {{ color:#ef8c86; }}
  .inventory-row .comparison-values {{ white-space:nowrap; }}
  .funds-button {{
    font:inherit; color:inherit; background:none; border:0; padding:0; cursor:help;
    max-width:100%; text-align:inherit; text-decoration:underline dotted rgba(232,161,105,.52);
    text-underline-offset:3px;
  }}
  .funds-button:focus-visible {{ outline:1px solid currentColor; outline-offset:2px; }}
  #funds-tip {{
    position:fixed; z-index:10000; pointer-events:none; font-size:12px; line-height:1.4;
    border:1px solid #795132; color:#efb27e; background:#161416; border-radius:5px;
    padding:6px 9px; max-width:calc(100vw - 16px); box-shadow:0 3px 12px #0008;
  }}
  .rarity-tag::before {{ content:""; width:5px; height:5px; background:rgb(var(--rarity-rgb)); transform:rotate(45deg); }}
  .detail-owner .rarity-tag {{ margin-left:auto; }}
  #dock-inspector .sb-card {{ padding: 6px 9px; gap: 4px; }}
  #dock-inspector .pb-col {{ min-width: 0; }}
  #dock-inspector .pb-tag {{ max-width: 100%; overflow-wrap: anywhere; }}
  @media (max-width: 1220px) {{
    .cockpit-grid {{ grid-template-columns: minmax(0, 1fr); }}
    .side-dock {{ position: static; max-height: none; }}
  }}
  .dock-body {{ padding: 13px 14px; display: flex; flex-direction: column; gap: 12px; }}
  .insp-sub .class-label, .detail-owner .class-label {{ display:inline-flex; gap:4px; align-items:center; }}
  .class-label .cls-ico {{ width:12px; height:12px; }}
  .character-name {{ color: var(--text); overflow-wrap:anywhere; min-width:0; }}
  .detail-owner {{ display:flex; flex-wrap:wrap; gap:6px; align-items:center; white-space:normal; margin-bottom:8px; }}
  .insp-title {{ font-size: 14.5px; font-weight: 600; color: var(--text); line-height: 1.3; }}
  .insp-sub {{ font-size: 11.5px; color: var(--muted); display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 3px; }}
  .insp-meta-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 8px 10px; border-radius: 4px; background: var(--bg); border: 1px solid var(--border);
    font-size: 12px;
  }}
  .insp-bars {{ display: flex; flex-direction: column; gap: 7px; }}
  .dock-tgt-list {{ display: flex; flex-direction: column; gap: 5px; max-height: 290px; overflow-y: auto; }}
  .dock-tgt-item {{
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 6px 9px; border-radius: 4px; background: var(--bg); border: 1px solid var(--border);
    font-size: 12px;
  }}
  .dock-tgt-item[data-kind="weapon"] {{ --kind-rgb: 226,179,70; box-shadow:inset 2px 0 0 #d5a94a; }}
  .dock-tgt-item[data-kind="curio"] {{ --kind-rgb: 99,143,255;
    box-shadow:inset 2px 0 0 #678ee1;
  }}
  .dock-tgt-item[data-kind="curio"] > .mono {{ color:#b5caff; }}
  .dock-tgt-item[data-kind] {{
    background: linear-gradient(105deg, rgba(var(--kind-rgb),.095), rgba(var(--kind-rgb),.035)), var(--bg);
    border-color: rgba(var(--kind-rgb),.24);
  }}
  .dock-tgt-item .class-label {{
    background: rgba(var(--kind-rgb),.07);
    border-color: rgba(var(--kind-rgb),.31);
  }}
  .dock-tgt-left {{ display: flex; align-items: center; gap: 6px; min-width: 0; overflow: hidden; }}
  .dock-tgt-name {{ color: var(--text); font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .dock-tgt-stat {{ font-family: var(--mono); font-size: 11px; color: var(--gold); white-space: nowrap; }}
  @media (min-width: 1221px) {{
    tr.detail-row {{ display: none; }}
  }}
  .panel {{
    position: relative;
    background: linear-gradient(180deg, rgba(21, 25, 34, 0.92) 0%, rgba(15, 18, 24, 0.96) 100%);
    border: 1px solid var(--border); border-radius: 6px; overflow: hidden;
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.42), inset 0 1px 0 rgba(226, 179, 70, 0.08);
    transition: border-color 0.2s ease, box-shadow 0.2s ease;
    animation: panelIn 0.24s cubic-bezier(0.16, 1, 0.3, 1) both;
  }}
  /* Re-rendered store tables should not replay the entrance effect on every click. */
  .class-table-panel {{ animation: none; }}
  .panel:hover {{
    border-color: rgba(226, 179, 70, 0.24);
    box-shadow: 0 14px 36px rgba(0, 0, 0, 0.52), inset 0 1px 0 rgba(226, 179, 70, 0.16);
  }}
  /* Imperium tactical brass corner brackets on panels */
  .panel::before, .panel::after {{
    content: ""; position: absolute; width: 10px; height: 10px; pointer-events: none; z-index: 3;
    border-color: rgba(226, 179, 70, 0.34); border-style: solid;
    transition: border-color 0.2s ease, width 0.2s ease, height 0.2s ease;
  }}
  .panel::before {{ top: 0; left: 0; border-width: 1.5px 0 0 1.5px; border-top-left-radius: 5px; }}
  .panel::after  {{ bottom: 0; right: 0; border-width: 0 1.5px 1.5px 0; border-bottom-right-radius: 5px; }}
  .panel:hover::before, .panel:hover::after {{ border-color: rgba(226, 179, 70, 0.65); width: 13px; height: 13px; }}
  .panel-target {{ border-color: var(--gold-bd); box-shadow: 0 12px 34px rgba(226, 179, 70, 0.09), inset 0 1px 0 rgba(226, 179, 70, 0.22); }}

  /* Wallet Strip (3D Tilt + Metallic Spotlight Cards) */
  .wallet-strip {{
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px;
    perspective: 900px;
  }}
  .w-cell {{
    position: relative; padding: 11px 14px;
    background: linear-gradient(180deg, rgba(20, 24, 33, 0.94) 0%, rgba(13, 16, 22, 0.96) 100%);
    border: 1px solid var(--border); border-radius: 6px;
    display: flex; align-items: center; gap: 11px;
    overflow: hidden; transform-style: preserve-3d;
    transition: transform 0.18s cubic-bezier(0.16, 1, 0.3, 1), border-color 0.2s ease, box-shadow 0.2s ease;
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(226, 179, 70, 0.08);
    will-change: transform;
  }}
  .w-cell::before {{
    content: ""; position: absolute; inset: 0; pointer-events: none; opacity: 0;
    background: radial-gradient(220px circle at var(--mx, 50%) var(--my, 50%), rgba(226, 179, 70, 0.14), transparent 68%);
    transition: opacity 0.22s ease;
  }}
  .w-cell:hover {{
    border-color: rgba(226, 179, 70, 0.42);
    box-shadow: 0 12px 26px rgba(0, 0, 0, 0.50), 0 0 18px rgba(226, 179, 70, 0.08);
  }}
  .w-cell:hover::before {{ opacity: 1; }}
  .w-icon {{
    width: 32px; height: 32px; border-radius: 5px; flex-shrink: 0;
    display: flex; align-items: center; justify-content: center;
    background: var(--bg); border: 1px solid var(--border);
    transition: transform 0.2s ease, box-shadow 0.2s ease;
  }}
  .w-cell:hover .w-icon {{ transform: translateZ(12px) scale(1.06); box-shadow: 0 4px 12px rgba(0, 0, 0, 0.5); }}
  .w-icon svg {{ width: 18px; height: 18px; display: block; }}
  .w-info {{ display: flex; flex-direction: column; gap: 1px; min-width: 0; position: relative; z-index: 1; }}
  .w-lbl {{ font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .w-val {{ font-family: var(--mono); font-size: 15px; font-weight: 600; font-variant-numeric: tabular-nums; color: var(--text); }}
  .p-ico {{ width: 13px; height: 13px; vertical-align: -2px; margin-right: 5px; display: inline-block; }}
  @media (max-width: 780px) {{
    .wallet-strip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  }}

  /* Banners */
  .rotation-wait {{
    display:flex; align-items:center; flex-wrap:wrap; gap:8px; width:100%; box-sizing:border-box;
    padding:10px 14px; font-size:14px; font-weight:600; color:#e1e6ed;
    border:1px solid #474134; border-left:3px solid #c49c4e; border-radius:6px;
    background:linear-gradient(100deg,#242119f5,#11161df5 68%);
  }}
  .rotation-wait small {{margin-left:auto;color:#c7b890;font:12px var(--mono);
  }}
  .rotation-wait svg {{ color:#e5b852; flex:none; width:18px;height:18px; }}
  .warn-banner {{
    padding: 10px 14px; border-radius: 6px; font-size: 12.5px;
    background: var(--red-bg); border: 1px solid var(--red-bd); color: #f5b5b5;
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }}
  .offline-banner {{
    padding: 10px 14px; border-radius: 6px; font-size: 12.5px;
    background: var(--blue-bg); border: 1px solid var(--blue-bd); color: #b8ddf5;
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }}

  /* Target Section */
  .panel-head {{
    padding: 10px 14px; background: var(--panel-alt); border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }}
  .target-head {{ background: rgba(226, 179, 70, 0.07); border-bottom-color: rgba(226, 179, 70, 0.22); }}
  .head-left {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .target-head h2 {{ margin: 0; font-size: 13px; font-weight: 700; letter-spacing: 0.04em; color: var(--gold); }}
  .head-hint {{ font-size: 11.5px; color: var(--muted); }}
  .target-empty-bar {{
    padding: 10px 14px; display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    font-size: 12.5px;
  }}
  .te-title {{ font-weight: 600; color: var(--text); }}

  /* Filter & Class Tabs Bar */
  .filter-bar {{
    display: flex; flex-direction: column; gap: 10px;
    padding: 12px 14px; background: var(--panel); border: 1px solid var(--border); border-radius: 6px;
  }}
  .tabs-row {{ display: flex; flex-direction: column; align-items: stretch; gap: 9px; }}
  .cls-tabs {{ display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }}
  .cls-tab {{
    appearance: none; font-family: inherit; font-size: 12px; font-weight: 500;
    padding: 5px 10px; border-radius: 4px; cursor: pointer;
    background: var(--bg); border: 1px solid var(--border); color: var(--muted);
    display: inline-flex; align-items: center; gap: 6px;
    transition: border-color 0.14s, color 0.14s, background 0.14s;
  }}
  .cls-tab:hover {{ border-color: var(--border-hi); color: var(--text); }}
  .cls-tab.active {{
    background: var(--gold-bg); border-color: var(--gold-bd); color: var(--gold); font-weight: 600;
  }}
  .cls-tab .t-cnt {{
    font-family: var(--mono); font-size: 10.5px; font-variant-numeric: tabular-nums;
    padding: 0 5px; border-radius: 3px; background: var(--elev); color: var(--text);
  }}
  .cls-tab.active .t-cnt {{ background: rgba(226, 179, 70, 0.22); color: var(--gold); }}

  .search-group {{ display: flex; align-items: center; gap: 7px 10px; flex-wrap: wrap; padding-top: 9px; border-top: 1px solid var(--border); }}
  .filter-set {{ display: inline-flex; align-items: center; gap: 6px; min-width: 0; }}
  .filter-caption {{ color: var(--muted); font-size: 10px; font-weight: 600; letter-spacing: .04em; white-space: nowrap; }}
  .filter-reset {{ padding: 5px 9px; font-size: 11.5px; }}
  @media (max-width: 640px) {{
    .search-group {{ gap: 8px; }}
    .search-input {{ flex: 1 1 180px; min-width: 0; max-width: 100%; }}
  }}
  .search-input {{
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 4px; padding: 5px 10px; font-size: 12.5px; font-family: inherit; width: 210px;
  }}
  .search-input:focus {{ outline: none; border-color: var(--gold-bd); }}
  .search-input::placeholder {{ color: var(--dim); }}

  /* Quick store/rarity segmented filter */
  .seg-group {{
    display: inline-flex; align-items: center; background: var(--bg);
    border: 1px solid var(--border); border-radius: 4px; overflow: hidden;
  }}
  .seg-btn {{
    appearance: none; background: transparent; border: none; border-right: 1px solid var(--border);
    color: var(--muted); font-family: inherit; font-size: 11.5px; font-weight: 500;
    padding: 5px 9px; cursor: pointer; transition: background 0.12s, color 0.12s;
  }}
  .seg-btn:last-child {{ border-right: none; }}
  @media (max-width: 480px) {{
    #quick-filters .seg-btn {{ padding-inline: 5px; }}
    #quick-filters [data-sf="rare"] {{ white-space:nowrap; }}
  }}
  .seg-btn:hover {{ color: var(--text); background: var(--elev); }}
  .seg-btn.active {{ background: var(--gold-bg); color: var(--gold); font-weight: 600; }}

  /* Class icon */
  .cls-ico {{ width: 14px; height: 14px; display: inline-block; vertical-align: -2px; flex-shrink: 0; }}
  .cls-head-ico {{ width: 18px; height: 18px; display: inline-block; vertical-align: -4px; margin-right: 7px; color: var(--gold); filter: drop-shadow(0 0 3px color-mix(in srgb, currentColor 28%, transparent)); }}

  /* Expandable stat bar drawer */
  tr.row-click {{ transition: background 0.15s ease; }}
  tr.row-click td:first-child {{ transition: box-shadow 0.16s ease; }}
  tr.row-click .c-name {{ transition: transform 0.16s ease, color 0.16s ease; }}
  tr.row-click:hover .c-name {{ transform: translateX(3px); color: #ffffff; }}
  tr.strip-target.row-click:hover td:first-child {{ box-shadow: inset 5px 0 0 var(--gold); }}
  tr.strip-weapon.row-click:hover td:first-child {{ box-shadow: inset 5px 0 0 var(--red); }}
  tr.strip-curio.row-click:hover td:first-child  {{ box-shadow: inset 5px 0 0 var(--blue); }}
  tr.row-open {{ background: rgba(210, 220, 235, .045); }}
  tr.row-selected td {{ border-block: 1px solid rgba(226,179,70,.36); }}
  tr.row-selected td:last-child {{ box-shadow: inset -1px 0 0 rgba(226,179,70,.42); }}
  @media (max-width:860px) {{
    tr.row-selected td:nth-child(5) {{ box-shadow: inset -1px 0 0 rgba(226,179,70,.42); }}
  }}
  .price-cell.low-funds, .insp-meta-row .low-funds {{ color:#e8a169; }}
  tr.detail-row:hover {{ background: #0b0e13 !important; }}
  tr.detail-row td {{
    padding: 13px 16px; background: linear-gradient(180deg, #0b0e13 0%, #0e1218 100%);
    white-space: normal; overflow: visible;
    border-top: 1px dashed rgba(226, 179, 70, 0.22);
    box-shadow: inset 0 6px 14px rgba(0, 0, 0, 0.45);
  }}
  .det-wrap {{ display: flex; flex-direction: column; gap: 10px; animation: drawerIn 0.2s cubic-bezier(0.16, 1, 0.3, 1) both; }}
  .det-top {{
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    font-size: 11.5px; color: var(--muted);
  }}
  .stat-bars {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; }}
  @media (max-width: 820px) {{ .stat-bars {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
  .sb-card {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 4px;
    padding: 8px 10px; display: flex; flex-direction: column; gap: 6px;
    transition: border-color 0.16s ease, transform 0.16s ease;
  }}
  .sb-card:hover {{ border-color: var(--border-hi); transform: translateY(-1px); }}
  .sb-card.sb-dump {{ border-color: var(--gold-bd); background: rgba(226, 179, 70, 0.06); }}
  .sb-head {{ display: flex; align-items: center; justify-content: space-between; gap: 6px; font-size: 11.5px; }}
  .sb-name {{ color: var(--text); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .sb-val {{ font-family: var(--mono); font-size: 11.5px; font-weight: 600; color: var(--text); }}
  .sb-dump .sb-val {{ color: var(--gold); }}
  .sb-track {{ height: 5px; background: #181e2a; border-radius: 2px; overflow: hidden; position: relative; }}
  .sb-fill-max, .sb-fill-cur {{
    position: absolute; left: 0; top: 0; bottom: 0;
    transform-origin: left center;
    animation: barFill 0.42s cubic-bezier(0.16, 1, 0.3, 1) both;
  }}
  .sb-fill-max {{ background: rgba(230, 235, 242, 0.28); }}
  .sb-fill-cur {{ background: linear-gradient(90deg, #7f9cc4, #b6cde8); animation-delay: 0.05s; }}
  .sb-dump .sb-fill-max {{ background: rgba(226, 179, 70, 0.32); }}
  .sb-dump .sb-fill-cur {{ background: linear-gradient(90deg, #c69630, #f0c965); }}

  /* Perks & Blessings inside drawer */
  .pb-grid {{ display: flex; flex-wrap: wrap; gap: 10px 18px; padding-top: 6px; border-top: 1px solid #191e28; }}
  .pb-col {{ display: flex; flex-direction: column; gap: 5px; min-width: 220px; flex: 1; }}
  .pb-lbl {{ font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); font-weight: 600; }}
  .pb-tags {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .pb-tag {{
    display: inline-flex; align-items: center; gap: 6px;
    padding: 3px 8px; border-radius: 4px; font-size: 11.5px;
    background: var(--panel); border: 1px solid var(--border); color: var(--text);
  }}
  .pb-tag.pb-t4 {{ border-color: var(--gold-bd); background: rgba(226, 179, 70, 0.08); }}
  .pb-tier {{
    flex-shrink: 0; white-space: nowrap;
    font-family: var(--mono); font-size: 10.5px; font-weight: 700;
    padding: 0 4px; border-radius: 2px; background: var(--elev); color: var(--muted);
  }}
  .pb-t4 .pb-tier {{ background: rgba(226, 179, 70, 0.22); color: var(--gold); }}

  /* Gothic Footer */
  .site-footer {{
    margin-top: 8px; padding: 14px 4px 4px;
    border-top: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    font-family: var(--mono); font-size: 11px; color: var(--dim); letter-spacing: 0.04em;
  }}
  .site-footer b {{ color: var(--muted); font-weight: 600; }}

  .legend-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    padding-top: 8px; border-top: 1px solid var(--border); font-size: 11.5px; color: var(--muted);
  }}
  .legend {{ display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }}
  .leg-item {{ display: inline-block; max-width: 100%; line-height: 1.5; }}
  .leg-item b {{ color: var(--text); font-weight: 500; margin-right: 4px; }}
  .sq {{ width: 9px; height: 9px; border-radius: 2px; display: inline-block; margin-right: 6px; }}
  .sq-y {{ background: var(--gold); }}
  .sq-r {{ background: var(--red); }}
  .sq-b {{ background: var(--blue); }}
  .sq-g {{ background: var(--dim); }}
  .toggle {{ display: inline-flex; align-items: center; gap: 7px; cursor: pointer; user-select: none; color: var(--muted); }}
  .toggle:hover {{ color: var(--text); }}
  .toggle input {{ width: 14px; height: 14px; accent-color: var(--gold); cursor: pointer; margin: 0; }}

  /* Tables */
  .cls-head {{
    padding: 9px 14px; background: var(--panel-alt); border-bottom: 1px solid rgba(226, 179, 70, 0.2);
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
  }}
  .cls-title {{ font-size: 14px; font-weight: 700; color: var(--text); }}
  .cls-toggle {{ all: unset; box-sizing: border-box; cursor: pointer; width: 100%; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 8px; }}
  .cls-toggle:focus-visible {{ outline: 2px solid var(--gold); outline-offset: 3px; }}
  .cls-toggle-end {{ display: inline-flex; align-items: center; gap: 8px; text-align: right; }}
  .cls-chevron {{ color: var(--class-accent, var(--gold)); font-size: 13px; flex: 0 0 auto; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="zealot"] {{ --class-accent: #d3b378; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="broker"] {{ --class-accent: #b6b273; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="dauntless"] {{ --class-accent: #c88f99; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="cryptic"] {{ --class-accent: #c28d77; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="psyker"] {{ --class-accent: #a49bc9; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="veteran"] {{ --class-accent: #8fae86; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="ogryn"] {{ --class-accent: #b3a384; }}
  :is(.cls-head,.cls-tab,.class-label)[data-cls="adamant"] {{ --class-accent: #899fb5; }}
  .cls-head .cls-head-ico, .cls-tab .cls-ico {{ color: var(--class-accent, var(--gold)); }}
  .cls-head[data-cls] {{
    background: linear-gradient(90deg, color-mix(in srgb, var(--class-accent, var(--gold)) 14%, #10141c), #10141c 76%);
    box-shadow: inset 3px 0 0 var(--class-accent, var(--gold));
    border-bottom-color: color-mix(in srgb, var(--class-accent, var(--gold)) 36%, #242a33);
  }}
  .pill.class-label {{
    flex: none;
    background: color-mix(in srgb, var(--class-accent,var(--muted)) 9%, transparent);
    border: 1px solid color-mix(in srgb, var(--class-accent,var(--muted)) 34%, transparent);
  }}
  .dock-tgt-left .class-label {{ padding: 1px 5px; font-size: 10px; }}
  .cls-head .cls-title, .class-label {{ color: color-mix(in srgb, var(--class-accent, var(--text)) 82%, white); }}
  .cls-tab.active:not([data-cls="all"]) {{ color: var(--class-accent); border-color: var(--class-accent); }}
  .header-info {{ color: #b6a77e; font-size: 11px; cursor: help; }}
  .item-type {{ display: inline-block; margin-left: 5px; padding: 1px 5px; border: 1px solid #39404b; border-radius: 3px; color: #a9b2be; font-size: 10px; font-weight: 500; white-space: nowrap; vertical-align: 1px; }}
  .cls-sub {{ font-family: var(--mono); font-size: 11.5px; color: var(--muted); margin-left: 8px; }}
  .tbl-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; min-width: 720px; table-layout: fixed; border-collapse: collapse; text-align: left; }}
  thead tr {{ background: #0c0f14; border-bottom: 1px solid var(--border); }}
  th {{
    padding: 7px 12px; font-size: 11px; font-weight: 600; text-transform: uppercase;
    letter-spacing: 0.065em; color: #aeb7c5;
  }}
  th:first-child, td:first-child {{ padding-left: 14px; }}
  th:last-child, td:last-child {{ padding-right: 14px; }}
  tbody tr {{ border-top: 1px solid #191e28; transition: background 0.1s; }}
  tbody tr:first-child {{ border-top: none; }}
  tbody tr:hover {{ background: rgba(255, 255, 255, 0.025); }}
  td {{ padding: 9px 12px; font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}

  .tbl-wrap td.price-cell {{ white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: normal; }}
  .tbl-wrap td.c-name {{ white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: anywhere; }}
  .tbl-wrap tr.row-click td:nth-child(4),
  .tbl-wrap tr.row-click td:nth-child(6) {{ white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: normal; }}
  @media (max-width: 860px) {{
    .tbl-wrap table {{ min-width: 0; }}
    .tbl-wrap colgroup,
    .tbl-wrap thead th:is(:nth-child(2), :nth-child(4), :nth-child(6)),
    .tbl-wrap tr.row-click td:is(:nth-child(2), :nth-child(4), :nth-child(6)) {{ display: none; }}
    .tbl-wrap thead th:nth-child(1) {{ width: 73px; }}
    .tbl-wrap thead th:nth-child(5) {{ width: 104px; }}
    .tbl-wrap th, .tbl-wrap td {{ padding-inline: 7px; }}
    .tbl-wrap .c-name, .tbl-wrap .c-cls {{ white-space: normal; overflow-wrap: anywhere; }}
    .tbl-wrap .p-ico {{ display: none; }}
  }}

  .mono {{ font-family: var(--mono); font-size: 12px; font-variant-numeric: tabular-nums; }}
  .muted {{ color: var(--muted); }}
  .right {{ text-align: right; }}
  .ml {{ margin-left: 6px; }}
  .c-name {{ font-size: 13px; font-weight: 500; color: var(--text); }}
  .yellow {{ color: var(--gold); font-weight: 600; }}
  .red {{ color: var(--red); font-weight: 500; }}
  .blue {{ color: var(--blue); font-weight: 500; }}
  .green {{ color: var(--green); font-weight: 600; }}
  .melk-lbl {{ color: var(--text); font-weight: 600; }}

  .stars {{ display: inline-block; margin-right: 6px; letter-spacing: 0.5px; font-size: 12.5px; line-height: 1; vertical-align: -0.5px; }}
  .stars-target {{ color: var(--gold); }}
  .stars-weapon {{ color: var(--red); }}
  .stars-curio  {{ color: var(--blue); }}
  .stars-dim    {{ color: var(--dim); }}
  .stars-rare   {{ text-shadow: 0 0 8px currentColor; }}

  .strip-target {{ background: rgba(226, 179, 70, 0.06); }}
  .strip-target td:first-child {{ box-shadow: inset 3px 0 0 var(--gold); }}
  .strip-weapon {{ background: rgba(224, 90, 90, 0.045); }}
  .strip-weapon td:first-child {{ box-shadow: inset 3px 0 0 var(--red); }}
  .strip-curio  {{ background: rgba(76, 163, 221, 0.045); }}
  .strip-curio td:first-child {{ box-shadow: inset 3px 0 0 var(--blue); }}
  .strip-alt {{ background:rgba(177,151,220,.037); }}
  .strip-alt td:first-child {{ box-shadow:inset 2px 0 0 #907ab6; }}
  .strip-alt .c-name {{ color:#ccc6db; }}
  .pill-alt {{ color:#c1ade1;border:1px solid #514461;background:#282333; }}
  .stars-alt,.alt-stat {{ color:#bda6df; }}
  .sq-alt {{ background:#bda6df; }}
  .strip-near {{ background:rgba(98,207,148,.058); }}
  .strip-near td:first-child {{ box-shadow:inset 2px 0 0 #5ab68a; }}
  .pill-near {{ color:#a0e9be;border:1px solid #36654d;background:#142c23; }}
  .near-stat {{ color:#8bdcaf; }}
  .sq-near {{ background:#8bdcaf; }}
  .strip-dim {{ opacity: 0.40; }}
  .strip-dim:hover {{ opacity: 0.88; }}

  .pill {{
    display: inline-block; white-space: nowrap; line-height: 1.25;
    padding: 2px 7px; border-radius: 4px; font-size: 11px; font-family: var(--mono); font-weight: 600;
  }}
  .pill-target {{ background: var(--gold-bg); color: var(--gold); border: 1px solid var(--gold-bd); }}
  .pill-weapon {{ background: var(--red-bg);  color: var(--red);  border: 1px solid var(--red-bd); }}
  .pill-curio  {{ background: var(--blue-bg); color: var(--blue); border: 1px solid var(--blue-bd); }}
  .pill-dim    {{ background: transparent; color: var(--muted); border: 1px solid var(--border); }}

  .empty-row {{ padding: 14px; color: var(--muted); font-size: 12.5px; }}
  .collapsed {{
    padding: 10px 14px; font-size: 12px; color: var(--muted);
    display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px;
  }}
  .collapsed b {{ color: var(--text); font-weight: 500; }}
  .hidden {{ display: none !important; }}

  /* Modals */
  .modal-bg {{
    position: fixed; inset: 0; background: rgba(5, 7, 10, 0.80);
    display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 999;
  }}
  .modal {{
    width: 100%; max-width: 720px; max-height: 88vh; overflow-y: auto;
    background: var(--panel); border: 1px solid var(--border-hi); border-radius: 6px;
    box-shadow: 0 24px 64px rgba(0, 0, 0, 0.72);
  }}
  .modal-sm {{ max-width: 560px; }}
  .modal-head {{
    padding: 12px 16px; border-bottom: 1px solid var(--border); background: var(--panel-alt);
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    position: sticky; top: 0; z-index: 2;
  }}
  .modal-head h3 {{
    margin: 0; font-size: 13.5px; font-weight: 700; letter-spacing: 0.04em;
    text-transform: uppercase; color: var(--gold);
  }}
  .modal-body {{ padding: 16px; display: flex; flex-direction: column; gap: 14px; }}
  .modal-foot {{
    padding: 11px 16px; border-top: 1px solid var(--border); background: var(--panel-alt);
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    position: sticky; bottom: 0;
  }}
  .sec-lbl {{
    font-size: 11px; font-weight: 600; color: var(--muted);
    text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 8px;
  }}
  .tgt-list {{ display: flex; flex-direction: column; gap: 6px; }}
  .tgt-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 8px 10px; border-radius: 5px; background: var(--bg); border: 1px solid var(--border);
    font-size: 12.5px;
  }}
  .tgt-meta {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }}
  .subtabs {{ display: flex; gap: 6px; margin-bottom: 10px; }}
  .subtab {{
    padding: 5px 12px; border-radius: 4px; font-size: 12px; cursor: pointer;
    border: 1px solid var(--border); background: var(--bg); color: var(--muted); font-family: inherit;
  }}
  .subtab.active {{ background: var(--gold-bg); border-color: var(--gold-bd); color: var(--gold); font-weight: 600; }}
  .form-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 10px; }}
  .field {{ display: flex; flex-direction: column; gap: 4px; }}
  .field label {{ font-size: 11.5px; color: var(--muted); }}
  .field select, .field input, .field textarea {{
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 4px; padding: 7px 9px; font-size: 12.5px; font-family: inherit;
  }}
  .field textarea {{ font-family: var(--mono); font-size: 11.5px; resize: vertical; min-height: 82px; }}
  .field select:focus, .field input:focus, .field textarea:focus {{ outline: none; border-color: var(--gold-bd); }}
  .info-note {{
    padding: 9px 12px; border-radius: 5px; font-size: 12px;
    background: var(--blue-bg); border: 1px solid var(--blue-bd); color: #b8ddf5;
  }}
  .status-txt {{ font-size: 12px; color: var(--muted); }}

  /* Token & Automation cards inside modals */
  .step-box {{
    padding: 11px 12px; border-radius: 5px; background: var(--bg); border: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 8px;
  }}
  .step-row {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }}
  .step-num {{
    font-family: var(--mono); font-size: 11px; font-weight: 700; color: var(--gold);
    background: var(--gold-bg); border: 1px solid var(--gold-bd); padding: 1px 6px; border-radius: 3px;
  }}
  .code-line {{
    font-family: var(--mono); font-size: 12px; color: var(--text);
    background: var(--panel); border: 1px solid var(--border); padding: 6px 10px; border-radius: 4px;
    user-select: all; word-break: break-all;
  }}
  .stat-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }}
  .stat-box {{
    padding: 9px 10px; border-radius: 5px; background: var(--bg); border: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 2px;
  }}
  .stat-box .s-k {{ font-size: 11px; color: var(--muted); }}
  .stat-box .s-v {{ font-family: var(--mono); font-size: 13px; font-weight: 600; color: var(--text); }}
  .task-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 10px 12px; border-radius: 5px; background: var(--bg); border: 1px solid var(--border);
  }}
  .task-name {{ font-weight: 600; font-size: 13px; color: var(--text); }}
  .task-desc {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; }}

  /* Toast feedback */
  .toast {{
    position: fixed; right: 18px; bottom: 18px; z-index: 1200;
    padding: 10px 14px; border-radius: 5px; font-size: 12.5px; font-weight: 500;
    background: var(--elev); border: 1px solid var(--border-hi); color: var(--text);
    box-shadow: 0 12px 32px rgba(0,0,0,0.55);
  }}
  .toast.ok {{ border-color: var(--green-bd); color: var(--green); }}
  .toast.err {{ border-color: var(--red-bd); color: var(--red); }}

</style>
</head>
<body>
<div class="bg-wall-wrap" aria-hidden="true">
  <div class="bg-wallpaper"></div>
  <div class="bg-wallpaper-lit" id="bg-wall-lit"></div>
</div>

<!-- WIDESCREEN GLSL LIVE DARKTIDE FLANK ART + CURSOR FX -->
<aside class="gl-flank gl-flank-left" aria-hidden="true">
  <canvas id="gl-flank-left"></canvas>
</aside>
<aside class="gl-flank gl-flank-right" aria-hidden="true">
  <canvas id="gl-flank-right"></canvas>
</aside>
<canvas id="fx-canvas" aria-hidden="true"></canvas>
<span class="side-caption cap-left" aria-hidden="true">SECTOR // TERTIUM-IV // ATOMA PRIME</span>
<span class="side-caption cap-right" aria-hidden="true">ORDO HERETICUS // MOURNINGSTAR</span>

<header class="topbar">
  <div id="scroll-bar" class="scroll-progress"></div>
  <div class="topbar-inner">
    <div class="brand">
      <svg class="brand-logo" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="12" fill="#10151e"/><polygon fill="#f3c761" points="7,51 29,10 35,10 31,22 16,51"/><polygon fill="#d59536" points="35,10 57,51 47,51 31,22"/><polygon fill="#ffe8a3" points="32,30 40,43 32,40 24,43"/><polygon fill="#eab24a" points="24,48 32,45 40,48 32,54"/></svg>
      <div>
        <div class="brand-title-row">
          <h1>Darktide Arsenal</h1>
          <span class="rot-chip">{esc(meta["hour_label"])} Rotasyonu &bull; Yenilenmeye <b id="countdown">-- dk</b></span>
          <span id="auto-scan-notice" class="auto-scan-notice hidden" role="status" aria-live="polite"></span>
        </div>
        <div class="brand-meta">
          <span class="scan-state"><span class="scan-state-dot{' ok' if scan_fresh else ''}" role="img" aria-label="{'Başarılı tarama' if scan_fresh else 'Tarama durumu uyarısı'}"></span>Son tarama: <span class="mono" style="color:var(--text)">{esc(meta["scanned_at"])}</span></span>
          <span>&bull;</span>
          <span>Kaynak: <span class="{source_badge_cls}">{esc(meta["source_label"])}</span></span>
          <button type="button" id="mod-status" aria-controls="sync-card" aria-expanded="false">Oyun modu: <span>Kontrol ediliyor</span></button>
          <span id="status-warning" class="status-warning hidden" role="status"></span>
        </div>
      </div>
    </div>

    <div class="top-actions">
      <a class="coffee-link" translate="no" title="Buy Me a Coffee" aria-label="Buy Me a Coffee" href="https://buymeacoffee.com/azkoary" target="_blank" rel="noopener noreferrer nofollow" referrerpolicy="no-referrer"><svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="#d6ad58" stroke-width="1.5" stroke-linecap="round"><path d="M3 7h11v4a5 5 0 0 1-5 5H8a5 5 0 0 1-5-5ZM14 8h1.5a2.5 2.5 0 0 1 0 5H14M6 4V2m4 2V2M2 18h14"/></svg><span>Buy Me a Coffee</span></a>
      <button id="btn-open-targets" class="btn btn-gold" type="button" aria-haspopup="dialog" aria-controls="target-modal">
        <svg width="15" height="15" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2.5"/><path d="M12 1v5m0 12v5M1 12h5m12 0h5"/></svg>
        Eşya Hedefleri <span class="count-tag count-gold" id="top-tgt-cnt">{active_target_cfg_count}</span>
      </button>
      <button id="btn-rescan" class="btn hidden" type="button">Şimdi Tara</button>
      <button id="btn-sfx-toggle" class="btn btn-icon" type="button" title="Ses ayarları" aria-label="Ses ayarları" aria-controls="sound-menu" aria-expanded="false">
        <svg id="ico-sfx-on" viewBox="0 0 24 24" fill="none"><path d="M11 5L6 9H3v6h3l5 4V5z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>
        <svg id="ico-sfx-off" class="hidden" viewBox="0 0 24 24" fill="none"><path d="M11 5L6 9H3v6h3l5 4V5z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M16 9l5 6M21 9l-5 6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
      </button>
      <div id="sound-menu" class="hidden" role="group" aria-label="Ses ayarları">
        <label><input type="checkbox" id="effects-on">Ses efektleri<output for="effects-level"></output></label>
        <input type="range" id="effects-level" min="0" max="100" aria-label="Ses efektleri">
        <label><input type="checkbox" id="alert-on">Mağaza bildirim sesi<output for="alert-level"></output></label>
        <input type="range" id="alert-level" min="0" max="100" aria-label="Mağaza bildirim sesi">
        <label><input type="checkbox" id="visual-on">Görsel mağaza bildirimleri</label>
      </div>
      {resource("language.html")}
    </div>
  </div>
</header>

<div class="wrap">
  <div id="offline-banner" class="offline-banner hidden">
    <span>Çevrimdışı dosya açıldı. Tüm kontroller için canlı paneli aç.</span>
    <a class="btn btn-gold" href="http://127.0.0.1:47891/" style="text-decoration:none">Canlı Panele Geç</a>
  </div>

  <div id="sync-card" hidden tabindex="0">
    <div id="sync-summary"></div>
    <details translate="no" id="shop-link" style="margin:8px 0;padding:8px;border:1px solid #303844;border-radius:5px;overflow-wrap:anywhere">
      <summary style="cursor:pointer;color:#e6bd69">Atoma</summary>
      <p style="line-height:1.5;max-width:48ch"></p>
      <input id="shop-session" type="password" autocomplete="off" spellcheck="false" maxlength="38000" style="width:100%;box-sizing:border-box;margin-bottom:7px;background:#0b0d11;border:1px solid #37404b;padding:7px;color:white">
      <button type="button" class="btn" id="shop-toggle"></button>
      <small style="display:block;color:#efba76" role="status"></small>
    </details>
    <div class="inventory-details" id="inventory-status-list">Kontrol ediliyor...</div>
  </div>
  <div id="setup-guide" hidden></div>
  <div id="scan-warning">{f'<div class="warn-banner"><span>{esc(meta["warning"])}</span></div>' if meta.get("warning") else ''}</div>

  <div class="wallet-strip">
    <div class="w-cell">
      <div class="w-icon" style="border-color:rgba(226,179,70,0.32)">
        <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path d="M5 4h14l2 2.5v11L19 20H5l-2-2.5v-11L5 4z" fill="rgba(226,179,70,0.16)" stroke="#e2b346" stroke-width="1.6"/>
          <path d="M9 8h6v2h-2v4h2v2H9v-2h2v-4H9V8z" fill="#e2b346"/>
          <path d="M7.5 11.2h9v1.6h-9z" fill="#e2b346"/>
        </svg>
      </div>
      <div class="w-info"><span class="w-lbl">Ordo Dockets</span><span class="w-val">{balance("credits")}</span></div>
    </div>
    <div class="w-cell">
      <div class="w-icon" style="border-color:rgba(184,196,212,0.30)">
        <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <rect x="4" y="6" width="5" height="14" rx="1.2" fill="rgba(184,196,212,0.22)" stroke="#b8c4d4" stroke-width="1.4"/>
          <rect x="9.5" y="4" width="5" height="16" rx="1.2" fill="rgba(184,196,212,0.30)" stroke="#d0dae6" stroke-width="1.5"/>
          <rect x="15" y="7.5" width="5" height="12.5" rx="1.2" fill="rgba(184,196,212,0.18)" stroke="#9aa8bc" stroke-width="1.4"/>
          <path d="M9.5 9.5h5M4 11h5M15 12.5h5" stroke="#d0dae6" stroke-width="1.2"/>
        </svg>
      </div>
      <div class="w-info"><span class="w-lbl">Plasteel</span><span class="w-val">{balance("plasteel")}</span></div>
    </div>
    <div class="w-cell">
      <div class="w-icon" style="border-color:rgba(92,200,255,0.35)">
        <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <polygon points="12,3 20,7.5 20,16.5 12,21 4,16.5 4,7.5" fill="rgba(92,200,255,0.16)" stroke="#5cc8ff" stroke-width="1.5" stroke-linejoin="round"/>
          <path d="M12 3v18M4 7.5l8 4.5 8-4.5" stroke="#8be0ff" stroke-width="1.3" stroke-linejoin="round"/>
          <polygon points="12,8 15.5,10 15.5,14 12,16 8.5,14 8.5,10" fill="rgba(139,224,255,0.35)"/>
        </svg>
      </div>
      <div class="w-info"><span class="w-lbl">Diamantine</span><span class="w-val">{balance("diamantine")}</span></div>
    </div>
    <div class="w-cell">
      <div class="w-icon" style="border-color:rgba(229,143,69,0.36)">
        <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path d="M6.5 6h11L20 17.5 18 19H6l-2-1.5L6.5 6z" fill="rgba(229,143,69,0.18)" stroke="#e58f45" stroke-width="1.6" stroke-linejoin="round"/>
          <path d="M8.5 10h7l1 5h-9l1-5z" fill="rgba(229,143,69,0.28)"/>
          <path d="M12 8.5v7.5M10 12.2h4" stroke="#f2b272" stroke-width="1.5" stroke-linecap="round"/>
        </svg>
      </div>
      <div class="w-info"><span class="w-lbl">Ordo Ingots (Melk)</span><span class="w-val">{balance("marks")}</span></div>
    </div>
  </div>

  <div class="cockpit-grid">
    <main class="cockpit-main">
      <div id="scan-offers">{buy_section_html}</div>

      <div class="filter-bar">
        <div class="tabs-row">
          <div id="cls-tabs" class="cls-tabs"></div>
          <div class="search-group">
            <div class="filter-set"><span class="filter-caption">MAĞAZA</span>
            <div id="quick-filters" class="seg-group" role="group" aria-label="Hızlı Filtre">
              <button class="seg-btn active" type="button" data-sf="all">Tümü</button>
              <button class="seg-btn" type="button" data-sf="Armoury">Armoury</button>
              <button class="seg-btn" type="button" data-sf="Melk">Melk</button>
              <button class="seg-btn" type="button" data-sf="rare">★3+ God Roll</button>
            </div>
            </div>
            <div class="filter-set"><span class="filter-caption">TÜR</span>
            <div id="type-filters" class="seg-group" role="group" aria-label="Eşya türü">
              <button class="seg-btn active" type="button" data-tf="all" aria-pressed="true">Tümü</button>
              <button class="seg-btn" type="button" data-tf="WEAPON_MELEE" aria-pressed="false">Yakın</button>
              <button class="seg-btn" type="button" data-tf="WEAPON_RANGED" aria-pressed="false">Uzak</button>
              <button class="seg-btn" type="button" data-tf="GADGET" aria-pressed="false">Curio</button>
            </div>
            </div>
            <button id="clear-filters" class="btn filter-reset" type="button">Filtreleri Temizle</button>
            <input id="search-box" class="search-input" type="search" placeholder="Silah, curio veya stat ara..." />
            <select class="btn" id="roll-mode" aria-label="Gösterilecek eşyalar">
              <option value="smart">Önerilenler</option>
              <option value="god">God Roll’lar</option>
              <option value="curios">Curio’lar</option>
              <option value="all">Hepsi</option>
            </select>
          </div>
        </div>
        <div class="legend-row">
          <div class="legend">
            <span class="leg-item"><span class="sq sq-y"></span><b>Sarı:</b> Hedef Eşya</span>
            <span class="leg-item"><span class="sq sq-r"></span><b>Kırmızı:</b> Önerilen Dump (<span class="red">★</span> %60 &bull; <span class="red">★★★</span> %61 &bull; <span class="red">★★★★★</span> %62)</span>
            <span class="leg-item"><span class="sq sq-b"></span><b>Mavi:</b> God Roll Curio (<span class="blue">★</span> Max Cap)</span>
            <span class="leg-item"><span class="sq sq-alt"></span><b>Lila:</b> Alternatif Dump</span>
            <span class="leg-item"><span class="sq sq-near"></span><b>Mint:</b> Geçici Curio</span>
            <span class="leg-item"><span class="sq sq-g"></span>Soluk: Envanterde / Diğer</span>
          </div>
        </div>
      </div>

      <div id="tables" style="display:flex;flex-direction:column;gap:12px;"></div>
      <div id="empty-summary" class="panel collapsed hidden"></div>
    </main>

    <aside class="side-dock">
      <section class="panel" id="dock-inspector">
        <div class="panel-head">
          <div class="head-left">
            <span class="ind ind-gold"></span>
            <span style="font-size:12px;font-weight:700;letter-spacing:0.05em;text-transform:uppercase;color:var(--gold)">Eşya Detayları</span>
          </div>
          <span id="inspector-rarity"><span class="head-hint">Satır seç</span></span>
        </div>
        <div id="inspector-body" class="dock-body"></div>
      </section>

      <section class="panel" id="dock-targets">
        <div class="panel-head">
          <div class="head-left">
            <span class="ind ind-green"></span>
            <span style="font-size:12px;font-weight:700;letter-spacing:0.05em;text-transform:uppercase;color:var(--text)">Hedeflenen Eşyalar</span>
          </div>
        </div>
        <div class="dock-body" style="padding:10px 12px">
          <label class="toggle alert-filter"><input type="checkbox" id="only-targets">Yalnızca hedef eşleşmelerini bildir</label>
          <div id="dock-targets-list" class="dock-tgt-list"></div>
        </div>
      </section>
    </aside>
  </div>

  <footer class="site-footer">
    <span><b>DARKTIDE ARSENAL</b> · v{APP_VERSION}</span>
    <span>Mağaza verileri oyun açıkken güncellenir.</span>
  </footer>
</div>

<!-- 1) HEDEF BUILD SEÇ & YÖNET MODALI -->
<div id="target-modal" class="modal-bg hidden">
  <div class="modal" role="dialog" aria-modal="true">
    <div class="modal-head">
      <h3>Eşya Hedeflerini Yönet</h3>
      <button class="btn" type="button" data-close="target-modal">Kapat</button>
    </div>
    <div class="modal-body">
      <div id="readonly-hint" class="info-note hidden">
        Çevrimdışı dosyadasın. Düzenlemek için canlı paneli aç: <b>http://127.0.0.1:47891</b>
      </div>

      <div>
        <div class="exchange-row"><div class="sec-lbl">Hedeflenen Eşyalar (<span id="cfg-count">0</span>)</div>
          <div><button type="button" class="btn" id="export-targets">Dışa aktar</button>
          <button type="button" class="btn" id="import-targets">İçe aktar</button>
          <input type="file" id="target-file" accept=".json,application/json" hidden></div>
        </div>
        <div id="cfg-list" class="tgt-list"></div>
      </div>

      <div id="add-section" style="border-top:1px solid var(--border);padding-top:14px;">
        <div class="sec-lbl">Yeni Hedef Ekle</div>
        <div class="subtabs">
          <button id="tab-add-w" class="subtab active" type="button">Silah Hedefi</button>
          <button id="tab-add-c" class="subtab" type="button">Curio Hedefi</button>
        </div>

        <div id="form-weapon" class="form-grid">
          <div class="field">
            <label>Sınıf</label>
            <select id="w-arch"></select>
          </div>
          <div class="field">
            <label>Silah</label>
            <select id="w-name"></select>
          </div>
          <div class="field">
            <label>Dump Stat (%60–62)</label>
            <select id="w-dump"></select>
          </div>
          <div class="field">
            <label>Mark Filtresi (Opsiyonel)</label>
            <input id="w-mark" type="text" placeholder="Tümü (örn: Mk X, Mk IV)" />
          </div>
          <div class="field">
            <label>Kısa Not (Opsiyonel)</label>
            <input id="w-note" type="text" placeholder="örn: Yakın dövüş" />
          </div>
          <div class="field" style="justify-content:flex-end;">
            <button id="btn-add-w" class="btn btn-gold" type="button">+ Listeye Ekle</button>
          </div>
        </div>

        <div id="form-curio" class="form-grid hidden">
          <div class="field">
            <label>Sınıf</label>
            <select id="c-arch"></select>
          </div>
          <div class="field">
            <label>Curio Özelliği</label>
            <select id="c-preset">
              <option value="toughness_17">+17% Toughness (Max Cap)</option>
              <option value="toughness_16">+16&ndash;17% Toughness</option>
              <option value="health_21">+21% Health (Max Cap)</option>
              <option value="health_20">+20&ndash;21% Health</option>
              <option value="stamina_any">+3 Stamina</option>
            </select>
          </div>
          <div class="field">
            <label>Envanterde Kaç Adet Olsun?</label>
            <select id="c-max">
              <option value="1">1 Adet</option>
              <option value="2" selected>2 Adet</option>
              <option value="3">3 Adet</option>
            </select>
          </div>
          <div class="field">
            <label>Kısa Not (Opsiyonel)</label>
            <input id="c-note" type="text" placeholder="örn: Dayanıklılık" />
          </div>
          <div class="field" style="justify-content:flex-end;">
            <button id="btn-add-c" class="btn btn-gold" type="button">+ Listeye Ekle</button>
          </div>
        </div>
      </div>
    </div>
    <div class="modal-foot">
      <span id="modal-status" class="status-txt">Kaydedince hedefler güncellenir ve mağaza otomatik taranır.</span>
      <button id="btn-save-targets" class="btn btn-gold" type="button">Kaydet &amp; Uygula</button>
    </div>
  </div>
</div>

<!-- 2) TOKEN BAĞLA & OTURUM MODALI -->
<div id="toast" class="toast hidden"></div>

<!--PANEL_BOOTSTRAP-->
<script id="english" type="text/plain">{resource("en.txt")}</script>
<script id="scan-data" type="application/json">{scan_json}</script>
<script id="locales" type="application/json">{locale_data()}</script>
<script>
{resource("language.js")}
const initialScan = JSON.parse(document.getElementById("scan-data").textContent);
let CLASSES = initialScan.classes;
let TARGETS_LIVE = initialScan.targets;
let INITIAL_TARGETS = initialScan.config;
let WEAPON_CATALOG = initialScan.catalog;
let CURIO_PROGRESS = initialScan.curio_progress || [];
let coverage = initialScan.coverage || {{}};
let lastAutomaticScan = initialScan.auto_scan;
let baseDocumentTitle = "";
let pendingTabNotice = "";
function updateTabTitle() {{
  baseDocumentTitle = "Darktide Arsenal — " + new Date().toTimeString().slice(0,5);
  const title = pendingTabNotice ? "● " + translate(pendingTabNotice) + " • " + baseDocumentTitle : baseDocumentTitle;
  if(document.title!==title)document.title=title;
}}
function clearTabNotice() {{
  if (!document.hidden && document.hasFocus()) {{
    pendingTabNotice = "";
    updateTabTitle();
  }}
}}
window.addEventListener("focus", clearTabNotice);
document.addEventListener("visibilitychange", clearTabNotice);
const CLASS_ICONS = {{
  zealot:    `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><path d="M12 3v18M7 8h10M9 17h6" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`,
  broker:    `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><path d="M9 3h6v4l3 6.5a4.5 4.5 0 0 1-4.1 6.5h-3.8A4.5 4.5 0 0 1 6 13.5L9 7V3z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M8 14h8" stroke="currentColor" stroke-width="1.6"/></svg>`,
  dauntless: `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><path d="M12 3c2 3.2 4.5 5.2 4.5 8.5a4.5 4.5 0 1 1-9 0C7.5 8.2 10 6.2 12 3z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M8 20h8M12 16v4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  cryptic:   `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="4" stroke="currentColor" stroke-width="1.8"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  psyker:    `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><path d="M13 3L6 13h5l-1 8 8-11h-5l0-7z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>`,
  veteran:   `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="7" stroke="currentColor" stroke-width="1.8"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  ogryn:     `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><path d="M5 5h14v7c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V5z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M9 10h6M12 10v5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  adamant:   `<svg class="cls-ico" viewBox="0 0 24 24" fill="none"><path d="M12 4v16M6 8h12M6 8l-2 5h4l-2-5zm12 0l-2 5h4l-2-5zM9 20h6" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>`
}};
const RARITY_LABELS = {{ 1: "Profane", 2: "Revered", 3: "Anointed", 4: "Exalted", 5: "Transcendent" }};
const ARCH_OPTIONS = [
  ["zealot", "Zealot"], ["broker", "Hive Scum"], ["dauntless", "Sister"], ["cryptic", "Skitarius"],
  ["psyker", "Psyker"], ["veteran", "Veteran"], ["ogryn", "Ogryn"], ["adamant", "Arbites"]
];
const ALL_DUMPS = [
  "Mobility", "Defences", "Collateral", "Damage", "Stability", "Ammo",
  "Warp Resistance", "Heat Management", "Charge Rate", "Thermal Resistance",
  "Crowd Control", "Quell Speed", "Cleave Damage", "Blast Radius", "Range", "Reload Speed", "Stopping Power",
  "Power Output", "Cleave Efficiency", "Cleave Targets", "Capacity", "Melee Damage"
];
const LIVE_MODE = Boolean(window.PANEL_TOKEN);
let draftTargets = JSON.parse(JSON.stringify(INITIAL_TARGETS || {{weapons:[], curios:[]}}));
const TIER_MAP = {{
  target: {{ strip: "strip-target", pill: "pill-target", statCls: "yellow", lbl: "HEDEF" }},
  weapon: {{ strip: "strip-weapon", pill: "pill-weapon", statCls: "red",    lbl: "GOD ROLL" }},
  curio:  {{ strip: "strip-curio",  pill: "pill-curio",  statCls: "blue",   lbl: "CURIO GR" }},
  unknown: {{ strip: "", pill: "pill-dim", statCls: "muted", lbl: "BELİRSİZ" }},
  near:   {{ strip: "strip-near", pill: "pill-near", statCls: "near-stat", lbl: "GEÇİCİ" }},
  alt:    {{ strip: "strip-alt", pill: "pill-alt", statCls: "alt-stat", lbl: "GOD ROLL" }},
  dim:    {{ strip: "strip-dim",    pill: "pill-dim",    statCls: "muted",  lbl: "DİĞER" }}
}};
let rollMode = "smart";
function inRollMode(i) {{
  if (rollMode === "god") return Number(i.stars) > 0;
  if (rollMode === "curios") return i.kind === "Curio";
  return rollMode === "all" || ["weapon","curio","near","target"].includes(i.tier);
}}
let activeClassFilter = "all";
let storeFilter = "all";
let typeFilter = "all";
const closedClasses = new Set();
let searchQuery = "";
let expandedRowKey = null;
let expandedBuyKey = null;
let selectedInspectItem = null;
let initialHtmlMtime = window.PANEL_HTML_VERSION || null;
let liveAutomationEnabled = true;

function esc(s) {{
  return String(s || "").replace(/[&<>"']/g, m => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[m]));
}}

let toastTimer = null;
function showToast(msg, kind) {{
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.className = "toast" + (kind ? " " + kind : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3600);
}}

function updateCountdown() {{
  const now = new Date();
  const ends = (coverage.armoury || []).filter(end=>end*1000>now.getTime());
  updateTabTitle();
  const chip=document.querySelector(".rot-chip"), el=document.getElementById("countdown");
  if(!chip||!el)return;
  const hour=now.toTimeString().slice(0,2)+":00";
  if(!ends.length){{
    if(chip.firstChild.nodeValue!==hour+" · ")chip.firstChild.nodeValue=hour+" · ";
    if(el.textContent!=="…")el.textContent="…";
    return;
  }}
  if(chip.firstChild.nodeValue?.slice(0,5)!==hour || el.textContent==="…")
    chip.firstChild.nodeValue=hour+" Rotasyonu • Yenilenmeye ";
  const rem=Math.ceil((Math.min(...ends)*1000-now.getTime())/60000);
  if(parseInt(el.textContent,10)!==rem)el.textContent=rem+" dk";
}}

function renderClassTabs() {{
  const wrap = document.getElementById("cls-tabs");
  if (!wrap) return;
  const totalOpp = CLASSES.reduce((acc, c) => acc + c.items.filter(inRollMode).length, 0);
  const parts = [
    `<button class="cls-tab${{activeClassFilter === "all" ? " active" : ""}}" type="button" data-cls="all">Tümü <span class="t-cnt">${{totalOpp}}</span></button>`
  ];
  const seen = new Set();
  CLASSES.forEach(c => {{
    const cid = c.id || c.archetype || "";
    if (seen.has(cid)) return;
    seen.add(cid);
    const cnt = CLASSES.filter(x => (x.id || x.archetype || "") === cid).reduce((n, x) => n + x.items.filter(inRollMode).length, 0);
    const active = activeClassFilter === cid ? " active" : "";
    const badge = cnt > 0 ? `<span class="t-cnt">${{cnt}}</span>` : "";
    const ico = CLASS_ICONS[cid] || "";
    parts.push(`<button class="cls-tab${{active}}" type="button" data-cls="${{esc(cid)}}">${{ico}}${{esc(c.label)}} ${{badge}}</button>`);
  }});
  wrap.innerHTML = parts.join("");
  wrap.querySelectorAll(".cls-tab").forEach(btn => {{
    btn.addEventListener("click", () => {{
      activeClassFilter = btn.getAttribute("data-cls") || "all";
      renderClassTabs();
      render();
    }});
  }});
}}

function romanTier(t) {{
  const map = {{ 1: "I", 2: "II", 3: "III", 4: "IV" }};
  return map[Number(t)] || "";
}}

function buildPerksBlessingsHtml(i) {{
  const perks = Array.isArray(i.perks) ? i.perks : [];
  const bless = Array.isArray(i.blessings) ? i.blessings : [];
  if (!perks.length && !bless.length) return "";
  const cols = [];
  if (bless.length) {{
    const tags = bless.map(b => {{
      const rt = romanTier(b.tier);
      const t4 = Number(b.tier) >= 4 ? " pb-t4" : "";
      return `<span class="pb-tag${{t4}}">${{rt ? `<span class="pb-tier">${{rt}}</span>` : ""}}${{esc(b.name || b.text)}}</span>`;
    }}).join("");
    cols.push(`<div class="pb-col"><span class="pb-lbl">Blessings</span><div class="pb-tags">${{tags}}</div></div>`);
  }}
  if (perks.length) {{
    const tags = perks.map(p => {{
      const rt = romanTier(p.tier);
      const t4 = Number(p.tier) >= 4 ? " pb-t4" : "";
      return `<span class="pb-tag${{t4}}">${{rt ? `<span class="pb-tier">${{rt}}</span>` : ""}}${{esc(p.name || p.text)}}</span>`;
    }}).join("");
    cols.push(`<div class="pb-col"><span class="pb-lbl">Perks</span><div class="pb-tags">${{tags}}</div></div>`);
  }}
  return `<div class="pb-grid">${{cols.join("")}}</div>`;
}}

function rarityLevel(item) {{
  const level = Number(item?.rarity);
  return Number.isInteger(level) && Object.hasOwn(RARITY_LABELS, level) ? level : 0;
}}

function rarityTag(item) {{
  const level = rarityLevel(item);
  return level ? `<span class="rarity-tag" translate="no">${{RARITY_LABELS[level]}}</span>` : "";
}}

function buildDetailHtml(i) {{
  const pbHtml = buildPerksBlessingsHtml(i);
  if (i.kind === "Silah" && Array.isArray(i.stats) && i.stats.length > 0) {{
    const minMax = Math.min(...i.stats.map(s => Number(s.max || 0)));
    const pot = Number(i.total_potential || i.stats.reduce((a, b) => a + Number(b.max || 0), 0));
    const bars = i.stats.map(s => {{
      const cur = Number(s.cur ?? s.current ?? 0);
      const mx = Number(s.max || 0);
      const isDump = mx === minMax && mx <= 62;
      return `
        <div class="sb-card${{isDump ? " sb-dump" : ""}}">
          <div class="sb-head">
            <span class="sb-name" title="${{esc(s.name)}}">${{esc(s.name)}}</span>
            <span class="sb-val">${{cur > 0 ? `${{cur}}→${{mx}}%` : `${{mx}}%`}}</span>
          </div>
          <div class="sb-track">
            <div class="sb-fill-max" style="width:${{Math.min(100, mx)}}%"></div>
            <div class="sb-fill-cur" style="width:${{Math.min(100, cur || mx)}}%"></div>
          </div>
        </div>
      `;
    }}).join("");
    return `
      <div class="det-wrap">
        <div class="det-top">
          <span><b>5 Stat Dağılımı</b> (Mevcut &rarr; Max 500 Potansiyel) &bull; Toplam: <span class="mono" style="color:var(--text)">${{pot}}</span>${{i.base_level ? ` &bull; Base Power: <span class="mono" style="color:var(--text)">${{i.base_level}}</span>` : ""}}</span>
        </div>
        <div class="stat-bars">${{bars}}</div>
        ${{pbHtml}}
        ${{inspectActions(i)}}
      </div>
    `;
  }}
  if (i.kind === "Curio") {{
    const pwr = Number(i.power || 0);
    const pct = Math.min(100, Math.round((pwr / 80) * 100));
    return `
      <div class="det-wrap">
        <div class="det-top">
          <span><b>Curio Detayı</b> &bull; Ana Stat: <span class="mono" style="color:var(--text)">${{esc(i.stat)}}</span>${{pwr ? ` &bull; Base Power: <span class="mono" style="color:var(--text)">${{pwr}}/80</span>` : ""}}</span>
        </div>
        <div class="sb-card" style="max-width:300px">
          <div class="sb-head"><span class="sb-name">Curio Base Rating</span><span class="sb-val">${{pwr ? pwr + " / 80" : "-"}}</span></div>
          <div class="sb-track"><div class="sb-fill-cur" style="width:${{pct}}%;background:var(--blue)"></div></div>
        </div>
        ${{pbHtml}}
        ${{inspectActions(i)}}
      </div>
    `;
  }}
  return `<div class="muted" style="font-size:12px">Bu eşya oyun içi mod taramasından geldiği için 5'li stat detayı mevcut değil — Web API taramasıyla görünür.</div>`;
}}

function renderDockTargets() {{
  const el = document.getElementById("dock-targets-list");
  if (!el) return;
  const ws = (INITIAL_TARGETS && INITIAL_TARGETS.weapons) || [];
  const cs = (INITIAL_TARGETS && INITIAL_TARGETS.curios) || [];
  const rows = [];
  ws.forEach(w => {{
    const mk = w.mark_contains ? ` (${{w.mark_contains.toUpperCase()}})` : "";
    rows.push(`
      <div class="dock-tgt-item" data-kind="weapon">
        <div class="dock-tgt-left">
          ${{classBadge(w.archetype)}}
          <span class="dock-tgt-name" title="${{esc(w.name_contains + mk)}}">${{esc(w.name_contains)}}${{esc(mk)}}</span>
        </div>
        <span class="dock-tgt-stat">${{esc((w.dumps || []).join("/"))}}</span>
      </div>
    `);
  }});
  cs.forEach(c => {{
    const keys = ["archetype", "stat_contains", "min_pct", "min_stamina", "min_power", "max_owned_count"];
    const entry = CURIO_PROGRESS.find(p => keys.every(k => (p.rule?.[k] ?? null) === (c[k] ?? null)));
    const timestamp = entry?.updated_at ? new Date(entry.updated_at.replace(" ", "T")).getTime() : NaN;
    const progress = entry && Number.isFinite(timestamp) && Date.now() >= timestamp && Number.isInteger(entry.count) ? entry.count : null;
    let desc = c.stat_contains || "Curio";
    if (c.min_pct) desc = `+${{c.min_pct}}% ${{c.stat_contains}}`;
    else if (c.min_stamina) desc = `+${{c.min_stamina}} Stamina`;
    rows.push(`
      <div class="dock-tgt-item" data-kind="curio">
        <div class="dock-tgt-left">
          ${{classBadge(c.archetype)}}
          <span class="dock-tgt-name">${{esc(desc)}}</span>
        </div>
        <span class="mono muted" style="font-size:11px" title="${{progress === null ? "Tüm karakterlerin envanter kaydı bekleniyor" : (entry.character_count > 1 ? "Aynı sınıftaki karakterler arasında en düşük sayı. " : "") + "Son envanter kaydı: " + esc(entry.updated_at)}}">${{progress === null ? "—" : progress}} / ${{Number(c.max_owned_count || 1)}}${{progress!==null && entry.interim>0 ? ` <b class="interim-count" tabindex="0" title="Geçici Curio">+${{entry.interim}}</b>` : ""}}</span>
      </div>
    `);
  }});
  el.innerHTML = rows.length ? rows.join("") : `<div class="muted" style="font-size:12px">Henüz aktif hedef yok.</div>`;
}}

{resource("actions.js")}
function renderInspector(item, clsLabel, charName) {{
  hideShortfall();
  const box = document.getElementById("inspector-body");
  if (!box) return;
  const panel = document.getElementById("dock-inspector");
  const level = rarityLevel(item);
  if (level) panel.dataset.rarity = String(level);
  else delete panel.dataset.rarity;
  document.getElementById("inspector-rarity").innerHTML = item ? rarityTag(item) : '<span class="head-hint">Satır seç</span>';
  if (!item) {{
    box.innerHTML = `<div class="muted" style="font-size:12px">İncelemek için soldaki tablodan bir silaha veya Curio'ya tıkla.</div>`;
    return;
  }}
  const m = TIER_MAP[item.tier] || TIER_MAP.dim;
  const stCnt = Number(item.stars || 0);
  const starHtml = item.star_str
    ? `<span class="stars stars-${{item.tier}}${{stCnt >= 3 ? " stars-rare" : ""}}">${{item.star_str}}</span>`
    : "";
  const isMelk = item.store_short === "Melk" || (item.price || "").includes("Ingots");
  const priceIco = isMelk
    ? `<svg class="p-ico" viewBox="0 0 24 24" fill="none"><path d="M6.5 6h11L20 17.5 18 19H6l-2-1.5L6.5 6z" fill="rgba(229,143,69,0.22)" stroke="#e58f45" stroke-width="2"/></svg>`
    : `<svg class="p-ico" viewBox="0 0 24 24" fill="none"><path d="M5 4h14l2 2.5v11L19 20H5l-2-2.5v-11L5 4z" fill="rgba(226,179,70,0.20)" stroke="#e2b346" stroke-width="2"/><path d="M9 8h6v2h-2v4h2v2H9v-2h2v-4H9V8z" fill="#e2b346"/></svg>`;

  let statsHtml = "";
  if (item.kind === "Silah" && Array.isArray(item.stats) && item.stats.length > 0) {{
    const minMax = Math.min(...item.stats.map(s => Number(s.max || 0)));
    const pot = Number(item.total_potential || item.stats.reduce((a, b) => a + Number(b.max || 0), 0));
    const bars = item.stats.map(s => {{
      const cur = Number(s.cur ?? s.current ?? 0);
      const mx = Number(s.max || 0);
      const isDump = mx === minMax && mx <= 62;
      return `
        <div class="sb-card${{isDump ? " sb-dump" : ""}}">
          <div class="sb-head">
            <span class="sb-name">${{esc(s.name)}}</span>
            <span class="sb-val">${{cur > 0 ? `${{cur}}→${{mx}}%` : `${{mx}}%`}}</span>
          </div>
          <div class="sb-track">
            <div class="sb-fill-max" style="width:${{Math.min(100, mx)}}%"></div>
            <div class="sb-fill-cur" style="width:${{Math.min(100, cur || mx)}}%"></div>
          </div>
        </div>
      `;
    }}).join("");
    statsHtml = `
      <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--muted)">
        <span>5 Stat (Mevcut &rarr; Max)</span>
        <span class="mono" style="color:var(--text)">Toplam ${{pot}}${{item.base_level ? " &bull; Base " + item.base_level : ""}}</span>
      </div>
      <div class="insp-bars">${{bars}}</div>
    `;
  }} else if (item.kind === "Curio") {{
    const pwr = Number(item.power || 0);
    const pct = Math.min(100, Math.round((pwr / 80) * 100));
    statsHtml = `
      <div class="sb-card">
        <div class="sb-head"><span class="sb-name">Curio Base Power</span><span class="sb-val">${{pwr ? pwr + " / 80" : "-"}}</span></div>
        <div class="sb-track"><div class="sb-fill-cur" style="width:${{pct}}%;background:var(--blue)"></div></div>
      </div>
    `;
  }}

  const pbHtml = buildPerksBlessingsHtml(item);
  box.innerHTML = `
    <div>
      <div class="insp-title">${{starHtml}}${{esc(item.name)}}</div>
      <div class="insp-sub">
        ${{detailOwner(item, clsLabel, charName)}}
        <span>${{esc(item.store_short)}}</span>
      </div>
    </div>
    <div class="insp-meta-row">
      <span class="mono ${{m.statCls}}">${{esc(item.stat)}}</span>
      <span class="mono${{item.low_funds ? " low-funds" : ""}}">${{priceContent(item, priceIco)}}</span>
    </div>
    ${{statsHtml}}
    ${{pbHtml}}
    ${{inspectActions(item)}}
    ${{item.note ? `<div class="muted" style="font-size:11.5px;border-top:1px solid var(--border);padding-top:8px">Not: <b style="color:var(--text);font-weight:500">${{esc(item.note)}}</b></div>` : ""}}
  `;
}}

function selectDefaultInspectItem() {{
  if (selectedInspectItem) return;
  if (Array.isArray(TARGETS_LIVE) && TARGETS_LIVE.length > 0) {{
    const t = TARGETS_LIVE[0];
    selectedInspectItem = {{ item: t, clsLabel: t.class_label, charName: t.char_name }};
    renderInspector(t, t.class_label, t.char_name);
    return;
  }}
  for (const c of CLASSES) {{
    const opp = (c.items || []).find(i => !["dim","alt"].includes(i.tier));
    if (opp) {{
      selectedInspectItem = {{ item: opp, clsLabel: c.label, charName: c.char_name }};
      renderInspector(opp, c.label, c.char_name);
      return;
    }}
  }}
  renderInspector(null);
}}

function itemTypeLabel(item) {{
  if (item.kind === "Curio" || item.weapon_type === "GADGET") return "Curio";
  if (item.weapon_type === "WEAPON_MELEE") return "Yakın";
  if (item.weapon_type === "WEAPON_RANGED") return "Uzak";
  return "—";
}}

function isSelectedOffer(item, clsLabel, charName) {{
  if (!selectedInspectItem || selectedInspectItem.clsLabel !== clsLabel || selectedInspectItem.charName !== charName) return false;
  const selected = selectedInspectItem.item;
  if (selected.owner_id && selected.owner_id !== item.owner_id) return false;
  return selected === item || Boolean(selected.offer_key && selected.offer_key === item.offer_key);
}}

function render() {{
  hideShortfall();
  saveView();
  const blocks = [];
  const collapsed = [];
  const q = searchQuery.trim().toLowerCase();

  const rowLookup = {{}};
  CLASSES.forEach(c => {{
    const cid = c.id || c.archetype || "";
    const characterKey = c.character_id || `${{cid}}|${{c.char_name || ""}}`;
    if (activeClassFilter !== "all" && cid !== activeClassFilter) return;

    let baseItems = c.items.filter(inRollMode);
    if (storeFilter === "Armoury") baseItems = baseItems.filter(i => i.store_short === "Armoury");
    else if (storeFilter === "Melk") baseItems = baseItems.filter(i => i.store_short === "Melk");
    else if (storeFilter === "rare") baseItems = baseItems.filter(i => Number(i.stars || 0) >= 3);

    if (typeFilter !== "all") baseItems = baseItems.filter(i =>
      typeFilter === "GADGET" ? i.kind === "Curio" : i.weapon_type === typeFilter
    );
    const visible = q
      ? baseItems.filter(i =>
          (i.name || "").toLowerCase().includes(q) ||
          (i.stat || "").toLowerCase().includes(q) ||
          (i.store_short || "").toLowerCase().includes(q) ||
          translate(i.note || "").toLowerCase().includes(q) || translate(itemTypeLabel(i)).toLowerCase().includes(q) || (i.note || "").toLowerCase().includes(q)
        )
      : baseItems;
    const hiddenCnt = c.items.length - baseItems.length;

    const noSubFilter = !q && storeFilter === "all" && typeFilter === "all" && activeClassFilter === "all";
    if (rollMode === "smart" && noSubFilter && visible.length === 0) {{
      collapsed.push({{ label: c.label, hiddenCnt }});
      return;
    }}
    if ((q || storeFilter !== "all" || typeFilter !== "all") && visible.length === 0) return;

    const rows = visible.length === 0
      ? `<tr><td colspan="${{mobileTables.matches ? 3 : 6}}" class="empty-row">Bu filtrede eşya yok.</td></tr>`
      : visible.map((i, rIdx) => {{
          const m = TIER_MAP[i.tier] || TIER_MAP.dim;
          const stCnt = Number(i.stars || 0);
          let badge = m.lbl;
          if (i.tier === "target") {{
            badge = i.kind === "Curio" ? "HEDEF CURIO" : (stCnt >= 5 ? "HEDEF ★5" : stCnt >= 3 ? "HEDEF ★3" : "HEDEF");
          }} else if (i.tier === "weapon" || (i.kind === "Silah" && stCnt > 0)) {{
            badge = stCnt >= 5 ? "AŞIRI NADİR" : stCnt >= 3 ? "NADİR GR" : "GOD ROLL";
          }} else if (i.kind === "Curio" && stCnt > 0) {{
            badge = "CURIO GR";
          }}
          const starHtml = i.star_str
            ? `<span class="stars stars-${{i.tier}}${{stCnt >= 3 ? " stars-rare" : ""}}" title="${{esc(i.star_title || "")}}">${{i.star_str}}</span>`
            : "";
          const storeCls = i.store_short === "Melk" ? "melk-lbl" : "muted";
          const isMelk = i.store_short === "Melk" || (i.price || "").includes("Ingots");
          const priceIco = isMelk
            ? `<svg class="p-ico" viewBox="0 0 24 24" fill="none"><path d="M6.5 6h11L20 17.5 18 19H6l-2-1.5L6.5 6z" fill="rgba(229,143,69,0.22)" stroke="#e58f45" stroke-width="2"/></svg>`
            : `<svg class="p-ico" viewBox="0 0 24 24" fill="none"><path d="M5 4h14l2 2.5v11L19 20H5l-2-2.5v-11L5 4z" fill="rgba(226,179,70,0.20)" stroke="#e2b346" stroke-width="2"/><path d="M9 8h6v2h-2v4h2v2H9v-2h2v-4H9V8z" fill="#e2b346"/></svg>`;
          const rKey = `${{characterKey}}|${{i.store_short}}|${{i.name}}|${{i.stat}}|${{rIdx}}`;
          rowLookup[rKey] = {{ item: i, clsLabel: c.label, charName: c.char_name }};
          const isOpen = expandedRowKey === rKey;
          const isSelected = isSelectedOffer(i, c.label, c.char_name);
          const mainRow = `
            <tr class="${{m.strip}} row-click${{isOpen ? " row-open" : ""}}${{isSelected ? " row-selected" : ""}}" data-rkey="${{esc(rKey)}}" title="5 stat & Blessing detayını incele">
              <td class="mono ${{storeCls}}">${{esc(i.store_short)}}</td>
              <td><span class="pill ${{m.pill}}">${{badge}}</span></td>
              <td class="c-name">${{upgradeMark(i)}}${{starHtml}}${{rarityDiamond(i)}}${{esc(i.name)}}${{newTag(i)}} <span class="item-type">${{esc(itemTypeLabel(i))}}</span></td>
              <td class="mono ${{m.statCls}}">${{esc(i.stat)}}</td>
              <td class="price-cell mono muted right${{i.low_funds ? " low-funds" : ""}}">${{priceContent(i, priceIco)}}</td>
              <td class="muted right" style="font-size:12px" title="${{esc(i.note)}}">${{esc(i.note)}}</td>
            </tr>
          `;
          const detRow = isOpen ? `<tr class="detail-row"${{rarityLevel(i) ? ` data-rarity="${{rarityLevel(i)}}"` : ""}}><td colspan="${{mobileTables.matches ? 3 : 6}}"><div class="detail-owner">${{detailOwner(i, c.label, c.char_name)}}${{rarityTag(i)}}</div>${{compactNote(i)}}${{buildDetailHtml(i)}}</td></tr>` : "";
          return mainRow + detRow;
        }}).join("");

    const headIco = (CLASS_ICONS[cid] || "").replace('class="cls-ico"', 'class="cls-head-ico"');
    blocks.push(`
      <div class="panel class-table-panel">
        <div class="cls-head" data-cls="${{esc(cid)}}">
          <button class="cls-toggle" type="button" data-collapse="${{esc(characterKey)}}" aria-expanded="${{!closedClasses.has(characterKey)}}">
            <span>${{headIco}}<span class="cls-title">${{esc(c.label)}}</span><span class="cls-sub">${{esc(c.char_name)}} &bull; Lv ${{esc(String(c.level || "—"))}}${{c.level && Number(c.true_level)>Number(c.level) ? " +" + (Number(c.true_level)-Number(c.level)) : ""}}</span></span>
            <span class="cls-toggle-end">${{rollMode === "smart" && hiddenCnt > 0 ? `<span class="muted" style="font-size:11.5px">${{hiddenCnt}} gizli</span>` : ""}}<span class="cls-chevron" aria-hidden="true">${{closedClasses.has(characterKey) ? "▸" : "▾"}}</span></span>
          </button>
        </div>
        <div class="tbl-wrap${{closedClasses.has(characterKey) ? " hidden" : ""}}">
          <table>
            <colgroup>
              <col style="width:82px" />
              <col style="width:105px" />
              <col />
              <col style="width:155px" />
              <col style="width:150px" />
              <col style="width:142px" />
            </colgroup>
            <thead>
              <tr>
                <th>Mağaza</th>
                <th>Durum</th>
                <th>Eşya</th>
                <th title="Dump: silahın düşük tutulan özelliği. Curio için ana özellik gösterilir.">Dump / Ana Stat <span class="header-info" aria-label="Dump, silahın düşük tutulan özelliğidir; curio için ana özellik gösterilir." tabindex="0">ⓘ</span></th>
                <th class="right">Fiyat</th>
                <th class="right">Not</th>
              </tr>
            </thead>
            <tbody>${{rows}}</tbody>
          </table>
        </div>
      </div>
    `);
  }});

  const tblWrap = document.getElementById("tables");
  if (blocks.length === 0 && (q || storeFilter !== "all" || typeFilter !== "all")) {{
    const reason = q ? `"${{esc(searchQuery)}}"` : (typeFilter !== "all" ? ({{WEAPON_MELEE:"Yakın", WEAPON_RANGED:"Uzak", GADGET:"Curio"}}[typeFilter]) : (storeFilter === "rare" ? "★3+ God Roll" : storeFilter));
    tblWrap.innerHTML = `<div class="panel empty-row">Bu rotasyonda ${{reason}} için eşleşen eşya yok.</div>`;
  }} else {{
    tblWrap.innerHTML = blocks.join("");
  }}

  tblWrap.querySelectorAll(".cls-toggle").forEach(button => {{
    button.addEventListener("click", () => {{
      const id = button.getAttribute("data-collapse");
      const closed = !closedClasses.has(id);
      if (closed) closedClasses.add(id); else closedClasses.delete(id);
      saveView();
      button.setAttribute("aria-expanded", String(!closed));
      const table = button.closest(".class-table-panel")?.querySelector(".tbl-wrap");
      if (table) table.classList.toggle("hidden", closed);
      const chevron = button.querySelector(".cls-chevron");
      if (chevron) chevron.textContent = closed ? "▸" : "▾";
    }});
  }});

  tblWrap.querySelectorAll("tr.row-click").forEach(tr => {{
    tr.addEventListener("click", () => {{
      const k = tr.getAttribute("data-rkey");
      const found = rowLookup[k];
      if (found) {{
        selectedInspectItem = found;
        renderInspector(found.item, found.clsLabel, found.charName);
      }}
      expandedBuyKey = null;
      expandedRowKey = (window.innerWidth <= 1220 && expandedRowKey === k) ? null : k;
      render();
      renderBuyTargets();
    }});
  }});

  const emptyBox = document.getElementById("empty-summary");
  if (collapsed.length > 0 && activeClassFilter === "all" && storeFilter === "all" && typeFilter === "all" && !q) {{
    emptyBox.classList.remove("hidden");
    emptyBox.innerHTML = `
      <div><b>Fırsat çıkmayan sınıflar:</b> ${{collapsed.map(x => `${{esc(x.label)}} (${{x.hiddenCnt}} gizli)`).join(" &bull; ")}}</div>
      <span>Tüm sonuçlar için “Hepsi” seçeneğini kullan.</span>
    `;
  }} else {{
    emptyBox.classList.add("hidden");
  }}
}}

function renderBuyTargets() {{
  const tbody = document.getElementById("buy-tbody");
  if (!tbody || !Array.isArray(TARGETS_LIVE) || TARGETS_LIVE.length === 0) return;
  tbody.innerHTML = TARGETS_LIVE.map((t, idx) => {{
    const stCnt = Number(t.stars || 0);
    const starHtml = t.star_str
      ? `<span class="stars stars-target${{stCnt >= 3 ? " stars-rare" : ""}}" title="${{esc(t.star_title || "")}}">${{t.star_str}}</span>`
      : "";
    const isMelk = t.store_short === "Melk" || (t.price || "").includes("Ingots");
    const priceIco = isMelk
      ? `<svg class="p-ico" viewBox="0 0 24 24" fill="none"><path d="M6.5 6h11L20 17.5 18 19H6l-2-1.5L6.5 6z" fill="rgba(229,143,69,0.22)" stroke="#e58f45" stroke-width="2"/></svg>`
      : `<svg class="p-ico" viewBox="0 0 24 24" fill="none"><path d="M5 4h14l2 2.5v11L19 20H5l-2-2.5v-11L5 4z" fill="rgba(226,179,70,0.20)" stroke="#e2b346" stroke-width="2"/><path d="M9 8h6v2h-2v4h2v2H9v-2h2v-4H9V8z" fill="#e2b346"/></svg>`;
    const bKey = `buy|${{idx}}|${{t.name}}`;
    const isOpen = expandedBuyKey === bKey;
    const isSelected = isSelectedOffer(t, t.class_label, t.char_name);
    const mainRow = `
      <tr class="strip-target row-click${{isOpen ? " row-open" : ""}}${{isSelected ? " row-selected" : ""}}" data-bkey="${{esc(bKey)}}" title="5 stat dağılımını görmek için tıkla">
        <td class="c-cls"><span class="class-label" data-cls="${{esc(t.arch)}}">${{esc(t.class_label)}}</span> <span class="muted">(${{esc(t.char_name)}})</span></td>
        <td class="c-store mono muted">${{esc(t.store_short)}}</td>
        <td class="c-name">${{upgradeMark(t)}}${{starHtml}}${{rarityDiamond(t)}}${{esc(t.name)}}${{newTag(t)}} <span class="item-type">${{esc(itemTypeLabel(t))}}</span></td>
        <td class="c-stat mono yellow">${{esc(t.stat)}}</td>
        <td class="c-price price-cell mono muted right${{t.low_funds ? " low-funds" : ""}}">${{priceContent(t, priceIco)}}</td>
        <td class="c-note muted right">${{esc(t.note)}}</td>
      </tr>
    `;
    const detRow = isOpen ? `<tr class="detail-row"${{rarityLevel(t) ? ` data-rarity="${{rarityLevel(t)}}"` : ""}}><td colspan="${{mobileTables.matches ? 3 : 6}}"><div class="detail-owner">${{detailOwner(t, t.class_label, t.char_name)}}${{rarityTag(t)}}</div>${{compactNote(t)}}${{buildDetailHtml(t)}}</td></tr>` : "";
    return mainRow + detRow;
  }}).join("");

  tbody.querySelectorAll("tr.row-click").forEach(tr => {{
    tr.addEventListener("click", () => {{
      const k = tr.getAttribute("data-bkey");
      const idx = Number((k || "").split("|")[1]);
      if (!Number.isNaN(idx) && TARGETS_LIVE[idx]) {{
        const t = TARGETS_LIVE[idx];
        selectedInspectItem = {{ item: t, clsLabel: t.class_label, charName: t.char_name }};
        renderInspector(t, t.class_label, t.char_name);
      }}
      expandedRowKey = null;
      expandedBuyKey = (window.innerWidth <= 1220 && expandedBuyKey === k) ? null : k;
      renderBuyTargets();
      render();
    }});
  }});
}}

document.querySelectorAll("#quick-filters .seg-btn").forEach(btn => {{
  btn.addEventListener("click", () => {{
    storeFilter = btn.getAttribute("data-sf") || "all";
    if (rollMode === "curios" && storeFilter === "rare") {{
      document.getElementById("roll-mode").value = rollMode = "all"; renderClassTabs();
    }}
    document.querySelectorAll("#quick-filters .seg-btn").forEach(b => {{ b.classList.toggle("active", b === btn); b.setAttribute("aria-pressed",String(b===btn)); }});
    render();
  }});
}});

document.querySelectorAll("#type-filters .seg-btn").forEach(btn => {{
  btn.addEventListener("click", () => {{
    typeFilter = btn.getAttribute("data-tf") || "all";
    if (rollMode === "curios" && typeFilter.startsWith("WEAPON_")) {{
      document.getElementById("roll-mode").value = rollMode = "all"; renderClassTabs();
    }}
    document.querySelectorAll("#type-filters .seg-btn").forEach(b => {{
      const active = b === btn;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    }});
    render();
  }});
}});

function resetFilters(mode) {{
  closedClasses.clear();
  activeClassFilter = storeFilter = typeFilter = "all";
  searchQuery = "";
  rollMode = mode;
  document.getElementById("search-box").value = "";
  document.getElementById("roll-mode").value = rollMode;
  document.querySelectorAll("#quick-filters .seg-btn").forEach(b => {{const active=b.dataset.sf==="all";b.classList.toggle("active",active);b.setAttribute("aria-pressed",String(active));}});
  document.querySelectorAll("#type-filters .seg-btn").forEach(b => {{
    const active = b.getAttribute("data-tf") === "all";
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  }});
  renderClassTabs();
  render();
}}
document.getElementById("clear-filters").addEventListener("click", () => resetFilters("smart"));

document.getElementById("roll-mode").addEventListener("change", e => {{
  rollMode = e.target.value;
  if (rollMode === "all") return resetFilters("all");
  if (rollMode === "curios") {{
    typeFilter = "all";
    if (storeFilter === "rare") storeFilter = "all";
    document.querySelectorAll("[data-tf],[data-sf]").forEach(b => {{
      const on = b.dataset.tf ? b.dataset.tf === typeFilter : b.dataset.sf === storeFilter;
      b.classList.toggle("active",on); b.setAttribute("aria-pressed",String(on));
    }});
  }}
  renderClassTabs();
  render();
}});
document.getElementById("search-box").addEventListener("input", e => {{
  searchQuery = e.target.value || "";
  render();
}});

// Modal close helpers
document.querySelectorAll("[data-close]").forEach(btn => {{
  btn.addEventListener("click", () => {{
    const id = btn.getAttribute("data-close");
    if (id) document.getElementById(id).classList.add("hidden");
  }});
}});
document.querySelectorAll(".modal-bg").forEach(bg => {{
  bg.addEventListener("click", e => {{
    if (e.target === bg) bg.classList.add("hidden");
  }});
}});
document.addEventListener("keydown", e => {{
  if (e.key === "Escape") {{
    document.querySelectorAll(".modal-bg").forEach(bg => bg.classList.add("hidden"));
  }}
}});

// === HEDEF BUILD SEÇ MODALI ===
function detailOwner(item, label, name) {{
  const duplicate = CLASSES.filter(c => (c.id || c.archetype) === item.arch).length > 1;
  const character = duplicate && name ? `<span class="character-name" translate="no">${{esc(name)}}</span>` : "";
  return classBadge(item.arch, label || item.class_label, "", true) + character;
}}

function classBadge(arch, label, suffix = "", icon = false) {{
  const symbol = icon && Object.hasOwn(CLASS_ICONS, arch) ? CLASS_ICONS[arch].replace("<svg ", '<svg aria-hidden="true" ') : "";
  return `<span class="pill class-label" data-cls="${{esc(arch || "")}}">${{symbol}}${{esc(label || archLabel(arch) || "")}}${{esc(suffix)}}</span>`;
}}

function archLabel(a) {{
  const found = ARCH_OPTIONS.find(x => x[0] === a);
  return found ? found[1] : a;
}}

let refreshWeaponOptions;
function initModalForms() {{
  const archHtml = ARCH_OPTIONS.map(([v, l]) => `<option value="${{v}}">${{l}}</option>`).join("");
  document.getElementById("w-arch").innerHTML = archHtml;
  document.getElementById("c-arch").innerHTML = archHtml;

  const archSel = document.getElementById("w-arch");
  const wSel = document.getElementById("w-name");
  const addWeapon = document.getElementById("btn-add-w");

  function syncWeaponOptions() {{
    const options = WEAPON_CATALOG.flatMap((w, idx) =>
      w.classes.includes(archSel.value) ? [new Option(w.label, idx)] : []
    );
    wSel.replaceChildren(...(options.length ? options : [new Option("Bu sınıf için doğrulanmış silah yok", "")]));
    wSel.disabled = addWeapon.disabled = !options.length;
    syncDefaultDump();
  }}
  const dSel = document.getElementById("w-dump");
  dSel.innerHTML = ALL_DUMPS.map(d => `<option value="${{esc(d)}}">${{esc(d)}}</option>`).join("");

  function syncDefaultDump() {{
    const w = wSel.disabled ? null : WEAPON_CATALOG[Number(wSel.value)];
    const mark = document.getElementById("w-mark").value.trim().toLowerCase().replace(/^mk[. ]*/, "");
    if (w) dSel.value = (w.marks?.[mark] || w.dumps)[0];
  }}
  document.getElementById("w-mark").addEventListener("input",syncDefaultDump);
  wSel.addEventListener("change", () => {{ document.getElementById("w-mark").value = ""; syncDefaultDump(); }});
  archSel.addEventListener("change", () => {{ document.getElementById("w-mark").value = ""; syncWeaponOptions(); }});
  refreshWeaponOptions = syncWeaponOptions;
  syncWeaponOptions();

  if (LIVE_MODE) {{
    if (!initialScan.profile) document.getElementById("btn-open-targets").disabled = true;
    document.getElementById("btn-rescan").classList.remove("hidden");
    refreshLiveStatus();
  }} else {{
    document.getElementById("readonly-hint").classList.remove("hidden");
    document.getElementById("add-section").classList.add("hidden");
    document.getElementById("btn-save-targets").disabled = true;
    // If local persistent server is running, seamlessly jump to live panel
    fetch("http://127.0.0.1:47891/health")
      .then(r => {{ if (r.ok) window.location.href = "http://127.0.0.1:47891/"; else document.getElementById("offline-banner").classList.remove("hidden"); }})
      .catch(() => document.getElementById("offline-banner").classList.remove("hidden"));
  }}
}}

function renderTargetDraft() {{
  const list = document.getElementById("cfg-list");
  const ws = draftTargets.weapons || [];
  const cs = draftTargets.curios || [];
  document.getElementById("cfg-count").textContent = ws.length + cs.length;

  const rows = [];
  ws.forEach((w, idx) => {{
    const mk = w.mark_contains ? ` (${{w.mark_contains.toUpperCase()}})` : "";
    rows.push(`
      <div class="tgt-row">
        <div class="tgt-meta">
          ${{classBadge(w.archetype)}}
          <span translate="no" class="c-name">${{esc(w.name_contains)}}${{esc(mk)}}</span>
          <span class="mono yellow">${{esc((w.dumps || []).join("/"))}} 60%</span>
          ${{w.note ? `<span translate="no" class="muted" style="font-size:12px">&bull; ${{esc(w.note)}}</span>` : ""}}
        </div>
        ${{LIVE_MODE ? `<button class="btn btn-danger" type="button" onclick="removeWeaponTarget(${{idx}})">Sil</button>` : ""}}
      </div>
    `);
  }});

  cs.forEach((c, idx) => {{
    let desc = c.stat_contains || "curio";
    if (c.min_pct) desc = `+${{c.min_pct}}%+ ${{c.stat_contains}}`;
    else if (c.min_stamina) desc = `+${{c.min_stamina}} Stamina${{c.min_power ? " (Base "+c.min_power+"+)" : ""}}`;
    rows.push(`
      <div class="tgt-row">
        <div class="tgt-meta">
          ${{classBadge(c.archetype, null, " • Curio")}}
          <span class="c-name">${{esc(desc)}}</span>
          <span class="mono muted">Hedef: ${{c.max_owned_count || 1}} adet</span>
          ${{c.note ? `<span translate="no" class="muted" style="font-size:12px">&bull; ${{esc(c.note)}}</span>` : ""}}
        </div>
        ${{LIVE_MODE ? `<button class="btn btn-danger" type="button" onclick="removeCurioTarget(${{idx}})">Sil</button>` : ""}}
      </div>
    `);
  }});

  list.innerHTML = rows.length ? rows.join("") : `<div class="muted" style="font-size:12.5px;padding:6px 2px;">Henüz aktif hedef yok. Aşağıdan ekleyebilirsin.</div>`;
}}

function markDirty() {{
  const st = document.getElementById("modal-status");
  if (st) {{
    st.textContent = "Kaydedilmemiş değişiklik var — 'Kaydet & Uygula' butonuna bas.";
    st.style.color = "var(--gold)";
  }}
}}

window.removeWeaponTarget = function(idx) {{
  draftTargets.weapons.splice(idx, 1);
  renderTargetDraft();
  markDirty();
}};
window.removeCurioTarget = function(idx) {{
  draftTargets.curios.splice(idx, 1);
  renderTargetDraft();
  markDirty();
}};

document.getElementById("btn-open-targets").addEventListener("click", () => {{
  draftTargets = JSON.parse(JSON.stringify(INITIAL_TARGETS || {{weapons:[], curios:[]}}));
  const st = document.getElementById("modal-status");
  if (st) {{
    st.textContent = "Kaydedince hedefler güncellenir ve mağaza otomatik taranır.";
    st.style.color = "var(--muted)";
  }}
  renderTargetDraft();
  document.getElementById("target-modal").classList.remove("hidden");
  prepareTarget(selectedInspectItem?.item);
}});

document.getElementById("tab-add-w").addEventListener("click", () => {{
  document.getElementById("tab-add-w").classList.add("active");
  document.getElementById("tab-add-c").classList.remove("active");
  document.getElementById("form-weapon").classList.remove("hidden");
  document.getElementById("form-curio").classList.add("hidden");
}});
document.getElementById("tab-add-c").addEventListener("click", () => {{
  document.getElementById("tab-add-c").classList.add("active");
  document.getElementById("tab-add-w").classList.remove("active");
  document.getElementById("form-curio").classList.remove("hidden");
  document.getElementById("form-weapon").classList.add("hidden");
}});

document.getElementById("btn-add-w").addEventListener("click", () => {{
  const arch = document.getElementById("w-arch").value;
  const wObj = WEAPON_CATALOG[Number(document.getElementById("w-name").value)];
  const dump = document.getElementById("w-dump").value;
  const mk = document.getElementById("w-mark").value.trim().toLowerCase();
  const note = document.getElementById("w-note").value.trim() || "Hedef Eşya";
  if (!wObj?.classes.includes(arch)) return;
  const dup = (draftTargets.weapons || []).some(w =>
    w.archetype === arch && w.name_contains === wObj.pattern &&
    (w.mark_contains || "") === mk && (w.dumps || []).includes(dump)
  );
  if (dup) {{
    const st = document.getElementById("modal-status");
    if (st) {{ st.textContent = "Bu silah hedefi zaten listede mevcut."; st.style.color = "var(--red)"; }}
    return;
  }}
  const item = {{ archetype: arch, name_contains: wObj.pattern, dumps: [dump], note }};
  if (mk) item.mark_contains = mk;
  draftTargets.weapons.push(item);
  document.getElementById("w-mark").value = "";
  document.getElementById("w-mark").dispatchEvent(new Event("input"));
  document.getElementById("w-note").value = "";
  renderTargetDraft();
  markDirty();
}});

document.getElementById("btn-add-c").addEventListener("click", () => {{
  const arch = document.getElementById("c-arch").value;
  const preset = document.getElementById("c-preset").value;
  const maxCnt = Number(document.getElementById("c-max").value) || 1;
  const noteInput = document.getElementById("c-note").value.trim();
  let item = {{ archetype: arch, max_owned_count: maxCnt }};
  if (preset === "toughness_17") {{ item.stat_contains = "toughness"; item.min_pct = 17; item.note = noteInput || "Max Cap %17"; }}
  else if (preset === "toughness_16") {{ item.stat_contains = "toughness"; item.min_pct = 16; item.note = noteInput || "Curio Hedefi (16-17%)"; }}
  else if (preset === "health_21") {{ item.stat_contains = "health"; item.min_pct = 21; item.note = noteInput || "Max Cap %21"; }}
  else if (preset === "health_20") {{ item.stat_contains = "health"; item.min_pct = 20; item.note = noteInput || "Curio Hedefi (20-21%)"; }}
  else if (preset === "stamina_any") {{ item.stat_contains = "stamina"; item.min_stamina = 3; item.note = noteInput || "+3 Stamina"; }}
  else return;
  const dup = (draftTargets.curios || []).some(c =>
    c.archetype === item.archetype && c.stat_contains === item.stat_contains &&
    (c.min_pct || 0) === (item.min_pct || 0) && (c.min_power || 0) === (item.min_power || 0)
  );
  if (dup) {{
    const st = document.getElementById("modal-status");
    if (st) {{ st.textContent = "Bu Curio hedefi zaten listede mevcut."; st.style.color = "var(--red)"; }}
    return;
  }}
  draftTargets.curios.push(item);
  document.getElementById("c-note").value = "";
  renderTargetDraft();
  markDirty();
}});

document.getElementById("btn-save-targets").addEventListener("click", async () => {{
  if (!LIVE_MODE) return;
  const btn = document.getElementById("btn-save-targets");
  const st = document.getElementById("modal-status");
  btn.disabled = true;
  st.textContent = "Kaydediliyor ve mağazalar güncelleniyor...";
  try {{
    const res = await fetch("/api/targets", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json", "X-Panel-Token": window.PANEL_TOKEN }},
      body: JSON.stringify({{ ...draftTargets, profile: initialScan.profile }})
    }});
    const data = await res.json();
    if (res.status === 409) {{ location.reload(); return; }}
    if (!res.ok || !data.ok) throw new Error(data.error || "Kaydedilemedi");
    if (data.warning) {{
      Object.assign(INITIAL_TARGETS, data.targets);
      draftTargets = JSON.parse(JSON.stringify(INITIAL_TARGETS));
      renderTargetDraft();
      renderDockTargets();
      st.textContent = data.warning;
      st.style.color = "var(--gold)";
      btn.disabled = false;
      return;
    }}
    window.location.reload();
  }} catch (err) {{
    st.textContent = "Hata: " + err.message;
    st.style.color = "var(--red)";
    btn.disabled = false;
  }}
}});

// === CANLI DURUM, TOKEN & OTOMASYON ===
function applyStatusUI(data) {{
  if (!data || !data.ok) return;

  if(data.shop && !linkBusy)paintLink(data.shop);
  if (data.mod) {{
    const modStatus = document.getElementById("mod-status");
    if (modStatus) {{
      const label = modStatus.querySelector("span");
      label.textContent = data.mod.active ? "Bağlı" : "Sinyal yok";
      label.className = data.mod.active ? "mod-live" : "";
      syncDetails(data.mod);
    }}
    const invList = document.getElementById("inventory-status-list");
    if (invList) {{
      const rows = (data.mod.inventories || []).map(c => {{
        const name = archLabel(c.archetype) + (c.name ? " · " + c.name : "");
        const when = c.updated_at || "Kayıt yok";
        return `<div class="inventory-row"><span>${{esc(name)}}</span><span title="${{c.fresh ? "Yeni envanter kaydı" : "Son kaydedilen envanter kullanılıyor"}}">${{esc(when)}}${{c.fresh ? " · Güncel" : " · Son kayıt"}}</span></div>`;
      }});
      invList.innerHTML = rows.length ? rows.join("") : "Henüz envanter kaydı yok.";
    }}
  }}
}}

let refreshingStatus = false;
let refreshQueued = false;
let delayedScan = false;
const modalWatcher = new MutationObserver(()=>{{
  if(delayedScan && !document.querySelector(".modal-bg:not(.hidden)")) refreshLiveStatus();
}});
document.querySelectorAll(".modal-bg").forEach(el=>modalWatcher.observe(el,{{attributes:true,attributeFilter:["class"]}}));
async function refreshLiveStatus() {{
  if (!LIVE_MODE) return;
  if (refreshingStatus) {{refreshQueued=true;return;}}
  refreshingStatus = true;
  try {{
    const status = () => fetch("/api/status", {{cache:"no-store", headers: {{ "X-Panel-Token": window.PANEL_TOKEN }} }});
    let res = await status();
    if (res.status === 403 && await renewPanelSession()) res = await status();
    if (!res.ok) return;
    const data = await res.json();
    if (data.profile !== initialScan.profile || data.version !== initialScan.version) {{ location.reload(); return; }}
    applyStatusUI(data);
    if(data.alerts && !pendingAlerts) applyAlerts(data.alerts);
    if (Array.isArray(data.curio_progress)) {{
      CURIO_PROGRESS = data.curio_progress;
      renderDockTargets();
    }}
    if (!data.html_mtime || data.html_mtime === initialHtmlMtime) return;
    if (initialHtmlMtime === null) {{
      initialHtmlMtime = data.html_mtime;
      return;
    }}

    const response = await fetch("/", {{ cache: "no-store" }});
    if (!response.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const scanData = page.getElementById("scan-data");
    if (!scanData) return;
    const scan = JSON.parse(scanData.textContent);
    if (scan.profile !== initialScan.profile) {{ location.reload(); return; }}


    if (scan.auto_scan && scan.auto_scan !== lastAutomaticScan) {{
      lastAutomaticScan = scan.auto_scan;
      if (!onlyTargets.checked || scan.auto_matches) {{
      if (alertPrefs.visual !== false) {{
      if (document.hidden || !document.hasFocus()) {{
        pendingTabNotice = scan.auto_matches ? "Hedef eşya bulundu" : page.querySelector("#scan-warning .warn-banner") ? "Kısmi tarama" : "Mağaza güncellendi";
      }}
      showToast(scan.auto_matches ? "Hedef eşya bulundu" : "Otomatik mağaza taraması tamamlandı", "ok");
      const notice = document.getElementById("auto-scan-notice");
      if (notice) {{
        notice.textContent = scan.auto_matches ? "Hedef eşya bulundu" : page.querySelector("#scan-warning .warn-banner") ? "Tarama kısmen tamamlandı" : "Mağaza güncellendi";
        notice.classList.remove("hidden");
        clearTimeout(window.autoScanNoticeTimer);
        window.autoScanNoticeTimer = setTimeout(() => notice.classList.add("hidden"), 6000);
      }}
      }}
      document.dispatchEvent(new CustomEvent("darktide:automatic-scan", {{ detail: scan.auto_scan }}));
      }}
    }}
    updateTabTitle();
    delayedScan=!!document.querySelector(".modal-bg:not(.hidden)");
    if (delayedScan) return;

    const selectors = [".rot-chip", ".brand-meta", "#scan-warning", "#scan-offers"];
    const regions = selectors.map(sel => [document.querySelector(sel), page.querySelector(sel)]);
    if (regions.some(([current, fresh]) => !current || !fresh)) return;

    coverage = scan.coverage || {{}};
    CLASSES = scan.classes;
    TARGETS_LIVE = scan.targets;
    INITIAL_TARGETS = scan.config;
    WEAPON_CATALOG = scan.catalog;
    CURIO_PROGRESS = scan.curio_progress || [];
    regions.forEach(([current, fresh]) => current.replaceChildren(...fresh.childNodes));
    setDetails(false);
    applyStatusUI(data);
    const newWallets = page.querySelectorAll(".w-val");
    document.querySelectorAll(".w-val").forEach((wallet, idx) => {{
      if (newWallets[idx]) wallet.textContent = newWallets[idx].textContent;
    }});
    if (activeClassFilter !== "all" && !CLASSES.some(c => c.id === activeClassFilter)) {{
      activeClassFilter = "all";
    }}
    const count = INITIAL_TARGETS.weapons.length + INITIAL_TARGETS.curios.length;
    document.getElementById("top-tgt-cnt").textContent = count;
    expandedRowKey = expandedBuyKey = null;
    // Keep the selected offer when it remains in the refreshed store.
    const previousSelection = selectedInspectItem;
    selectedInspectItem = null;
    if (previousSelection) {{
      const prev = previousSelection.item;
      for (const character of CLASSES) {{
        if (prev.owner_id && prev.owner_id !== character.character_id) continue;
        const match = character.items.find(item => prev.offer_key && item.offer_key === prev.offer_key);
        if (match) {{
          selectedInspectItem = {{ item: match, clsLabel: character.label, charName: character.char_name }};
          break;
        }}
      }}
    }}
    refreshWeaponOptions();
    updateCountdown();
    if (selectedInspectItem) renderInspector(selectedInspectItem.item, selectedInspectItem.clsLabel, selectedInspectItem.charName);
    else selectDefaultInspectItem();
    renderBuyTargets();
    renderClassTabs();
    render();
    renderDockTargets();
    initialHtmlMtime = data.html_mtime;
    dropExpired();
  }} catch {{
    // Try again on the next poll if the panel was briefly unavailable.
  }} finally {{
    refreshingStatus = false;
    if(refreshQueued) {{refreshQueued=false;void refreshLiveStatus();}}
  }}
}}

document.getElementById("btn-rescan").addEventListener("click", async () => {{
  if (!LIVE_MODE) return;
  const btn = document.getElementById("btn-rescan");
  btn.disabled = true;
  btn.textContent = "Taranıyor...";
  try {{
    const res = await fetch("/api/rescan", {{ method: "POST", headers: {{ "X-Panel-Token": window.PANEL_TOKEN }} }});
    if (!res.ok) throw new Error();
    const result = await res.json();
    await refreshLiveStatus();
    if (result.warning) showToast(result.warning, "err");
    btn.disabled = false;
    btn.textContent = "Şimdi Tara";
  }} catch {{
    btn.disabled = false;
    btn.textContent = "Şimdi Tara";
    showToast("Tarama sırasında hata oluştu", "err");
  }}
}});

if (LIVE_MODE) {{
  if(window.ARSENAL_ALERTS) void followPanel();
  setInterval(refreshLiveStatus, 8000);
  window.addEventListener("focus",refreshLiveStatus);
  window.addEventListener("pageshow",refreshLiveStatus);
  document.addEventListener("resume",refreshLiveStatus);
  document.addEventListener("visibilitychange", () => {{
    if (!document.hidden) refreshLiveStatus();
  }});
  if (!window.PANEL_DAEMON) {{
    setInterval(() => {{
      fetch("/api/ping", {{ method: "POST", headers: {{ "X-Panel-Token": window.PANEL_TOKEN }} }}).catch(() => {{}});
    }}, 10000);
    window.addEventListener("pagehide", () => {{
      try {{
        navigator.sendBeacon("/api/bye?t=" + encodeURIComponent(window.PANEL_TOKEN));
      }} catch {{}}
    }});
  }}
}}

updateCountdown();
function tickClock() {{
  updateCountdown();
  setTimeout(tickClock,60020-Date.now()%60000);
}}
setTimeout(tickClock,60020-Date.now()%60000);
window.addEventListener("focus",updateCountdown);
document.addEventListener("visibilitychange",updateCountdown);
setInterval(dropExpired, 3000);
window.addEventListener("focus",dropExpired);
document.addEventListener("visibilitychange",dropExpired);
setInterval(renderDockTargets, 30000);
const mobileTables = window.matchMedia("(max-width: 860px)");
mobileTables.addEventListener("change", () => {{
  renderBuyTargets();
  render();
}});
restoreView();
selectDefaultInspectItem();
renderBuyTargets();
renderClassTabs();
render();
renderDockTargets();
initModalForms();

// === AAA DARKTIDE 3D PARALLAX, SCROLL-SYNC, EMBER TRAIL & CARD TILT ENGINE ===
(function initDarktideFX() {{
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const scrollBar = document.getElementById("scroll-bar");

  // 2) 3D Perspective Tilt + Metallic Spotlight on Wallet Cards
  document.querySelectorAll(".w-cell").forEach(card => {{
    card.addEventListener("mousemove", e => {{
      if (reduceMotion) return;
      const r = card.getBoundingClientRect();
      const x = e.clientX - r.left;
      const y = e.clientY - r.top;
      const px = x / r.width;
      const py = y / r.height;
      card.style.setProperty("--mx", x.toFixed(1) + "px");
      card.style.setProperty("--my", y.toFixed(1) + "px");
      const rx = (0.5 - py) * 7.5;
      const ry = (px - 0.5) * 9.0;
      card.style.transform = `perspective(700px) rotateX(${{rx.toFixed(2)}}deg) rotateY(${{ry.toFixed(2)}}deg) translateY(-2px)`;
    }});
    card.addEventListener("mouseleave", () => {{
      card.style.transform = "";
    }});
  }});

  if (reduceMotion) return;

  // 3) Native WebGL GLSL Live-Art Flanks (Real-Time Normal Lighting + Warm Flicker + Flowing Incense — Zero Breathing, Zero Parallax)
  let vw = window.innerWidth;
  let vh = window.innerHeight;
  let dpr = Math.min(window.devicePixelRatio || 1, 2);
  let targetNx = 0, targetNy = 0;
  let curNx = 0, curNy = 0;

  function updateScrollTarget() {{
    const sy = window.scrollY || 0;
    const maxS = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    const ratio = Math.max(0, Math.min(1, sy / maxS));
    if (scrollBar) scrollBar.style.width = (ratio * 100).toFixed(2) + "%";
  }}
  updateScrollTarget();
  window.addEventListener("scroll", updateScrollTarget, {{ passive: true }});
  window.addEventListener("resize", updateScrollTarget, {{ passive: true }});
  new ResizeObserver(updateScrollTarget).observe(document.body);

  function createGLSLFlank(canvasId, imgSrc, isRight) {{
    if (location.protocol === "file:") return null;
    const canvas = document.getElementById(canvasId);
    if (!canvas) return null;
    const gl = canvas.getContext("webgl", {{ alpha: true, antialias: false, powerPreference: "high-performance" }});
    if (!gl) {{
      // Clean static fallback if WebGL is unavailable
      canvas.parentElement.style.backgroundImage = `url("${{imgSrc}}")`;
      canvas.parentElement.style.backgroundSize = "cover";
      canvas.parentElement.style.backgroundPosition = isRight ? "right center" : "left center";
      return null;
    }}

    const vsSrc = `
      attribute vec2 a_pos;
      varying vec2 v_uv;
      void main() {{
        v_uv = a_pos * 0.5 + 0.5;
        v_uv.y = 1.0 - v_uv.y;
        gl_Position = vec4(a_pos, 0.0, 1.0);
      }}
    `;
    const fsSrc = `
      precision mediump float;
      uniform sampler2D u_tex;
      uniform vec2 u_res;
      uniform vec2 u_imgSize;
      uniform vec2 u_mouse;
      uniform float u_time;
      uniform float u_isRight;
      varying vec2 v_uv;

      float hash(vec2 p) {{
        return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
      }}
      float noise(vec2 p) {{
        vec2 i = floor(p);
        vec2 f = fract(p);
        f = f * f * (3.0 - 2.0 * f);
        return mix(
          mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
          mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x),
          f.y
        );
      }}
      float fbm(vec2 p) {{
        float v = 0.0, a = 0.5;
        for (int i = 0; i < 4; i++) {{
          v += a * noise(p);
          p = p * 2.04 + vec2(1.7, 9.2);
          a *= 0.5;
        }}
        return v;
      }}
      float luma(vec3 c) {{
        return dot(c, vec3(0.299, 0.587, 0.114));
      }}

      void main() {{
        // Cover-fit UV anchored to outer cathedral edge (no stretching, no breathing)
        float cAsp = u_res.x / max(1.0, u_res.y);
        float iAsp = u_imgSize.x / max(1.0, u_imgSize.y);
        vec2 uv = v_uv;
        if (cAsp < iAsp) {{
          float scaleX = cAsp / iAsp;
          uv.x = u_isRight > 0.5 ? (1.0 - scaleX + v_uv.x * scaleX) : (v_uv.x * scaleX);
        }} else {{
          float scaleY = iAsp / cAsp;
          uv.y = 0.5 + (v_uv.y - 0.5) * scaleY;
        }}

        vec3 base = texture2D(u_tex, uv).rgb;

        // Real-time Sobel normal map derived from carved stonework & brass relief luminance
        vec2 px = 1.6 / max(vec2(1.0), u_imgSize);
        float lL = luma(texture2D(u_tex, uv + vec2(-px.x, 0.0)).rgb);
        float lR = luma(texture2D(u_tex, uv + vec2( px.x, 0.0)).rgb);
        float lU = luma(texture2D(u_tex, uv + vec2(0.0, -px.y)).rgb);
        float lD = luma(texture2D(u_tex, uv + vec2(0.0,  px.y)).rgb);
        vec3 N = normalize(vec3((lL - lR) * 3.4, (lU - lD) * 3.4, 0.55));

        // Dynamic cursor-driven torchlight & metallic brass specular across reliefs
        vec2 lightPos = vec2(u_isRight > 0.5 ? (0.35 + u_mouse.x * 0.45) : (0.65 + u_mouse.x * 0.45), 0.5 + u_mouse.y * 0.45);
        vec3 L = normalize(vec3(lightPos - v_uv, 0.42));
        float dist = length(lightPos - v_uv);
        float atten = 1.0 / (1.0 + dist * dist * 2.6);

        float diff = max(dot(N, L), 0.0);
        vec3 H = normalize(L + vec3(0.0, 0.0, 1.0));
        float spec = pow(max(dot(N, H), 0.0), 22.0);

        // Identify warm brass/candlelight pixels for authentic metallic glint & gentle candle flicker
        float brassMask = smoothstep(0.18, 0.60, base.r - base.b * 0.65) * smoothstep(0.14, 0.45, luma(base));
        float candleMask = smoothstep(0.55, 0.92, base.r) * smoothstep(0.35, 0.80, base.g);
        float flicker = 0.92 + 0.14 * sin(u_time * 4.3 + u_isRight * 2.1) * sin(u_time * 2.7 + 0.8);

        vec3 lit = base * (0.94 + diff * atten * 0.55);
        lit += vec3(1.0, 0.78, 0.38) * spec * atten * (0.28 + brassMask * 0.95);
        lit += base * candleMask * (flicker - 0.92) * 0.65;

        // Subtle flowing incense smoke wisps drifting upward in the dark cathedral depth
        vec2 smokeUv = vec2(v_uv.x * 2.6, v_uv.y * 3.4 + u_time * 0.14);
        float s1 = fbm(smokeUv);
        float s2 = fbm(smokeUv * 1.6 - vec2(u_time * 0.06, -u_time * 0.10));
        float smoke = smoothstep(0.42, 0.82, s1 * 0.6 + s2 * 0.4);
        float darkMask = 1.0 - smoothstep(0.05, 0.36, luma(base));
        lit += vec3(0.52, 0.55, 0.62) * smoke * darkMask * 0.095;

        // Full-height gothic columns with soft dark vignette at top/bottom (no corner bleed) and smooth inner alpha fade
        float innerMask = u_isRight > 0.5
          ? smoothstep(0.0, 0.48, v_uv.x)
          : smoothstep(1.0, 0.52, v_uv.x);
        float vertShade = smoothstep(0.0, 0.08, v_uv.y) * smoothstep(1.0, 0.92, v_uv.y);
        lit *= (0.45 + 0.55 * vertShade);
        float alpha = innerMask * 0.96;

        gl_FragColor = vec4(lit * alpha, alpha);
      }}
    `;

    function compile(type, src) {{
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      return sh;
    }}
    const prog = gl.createProgram();
    gl.attachShader(prog, compile(gl.VERTEX_SHADER, vsSrc));
    gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, fsSrc));
    gl.linkProgram(prog);
    gl.useProgram(prog);

    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, -1,1, 1,-1, 1,1]), gl.STATIC_DRAW);
    const aPos = gl.getAttribLocation(prog, "a_pos");
    gl.enableVertexAttribArray(aPos);
    gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);

    const uRes = gl.getUniformLocation(prog, "u_res");
    const uImgSize = gl.getUniformLocation(prog, "u_imgSize");
    const uMouse = gl.getUniformLocation(prog, "u_mouse");
    const uTime = gl.getUniformLocation(prog, "u_time");
    const uIsRight = gl.getUniformLocation(prog, "u_isRight");

    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

    let ready = false;
    let imgW = 900, imgH = 1600;
    let cw = 0, ch = 0;

    function resize() {{
      const rect = canvas.getBoundingClientRect();
      const w = Math.round(rect.width * Math.min(window.devicePixelRatio || 1, 1.5));
      const h = Math.round(rect.height * Math.min(window.devicePixelRatio || 1, 1.5));
      cw = w; ch = h;
      if (w < 10 || h < 10) return;
      if (canvas.width !== w || canvas.height !== h) {{
        canvas.width = w;
        canvas.height = h;
      }}
      gl.viewport(0, 0, w, h);
    }}

    const img = new Image();
    img.onload = () => {{
      imgW = img.naturalWidth || 900;
      imgH = img.naturalHeight || 1600;
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
      ready = true;
      resize();
    }};
    img.src = imgSrc;

    function draw(timeSec, mx, my) {{
      if (!ready || cw < 10 || ch < 10) return;
      gl.clearColor(0.0, 0.0, 0.0, 0.0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.useProgram(prog);
      gl.uniform2f(uRes, cw, ch);
      gl.uniform2f(uImgSize, imgW, imgH);
      gl.uniform2f(uMouse, mx, my);
      gl.uniform1f(uTime, timeSec);
      gl.uniform1f(uIsRight, isRight ? 1.0 : 0.0);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
    }}

    return {{ draw, resize }};
  }}

  const glLeft = createGLSLFlank("gl-flank-left", "assets/flank_left.jpg", false);
  const glRight = createGLSLFlank("gl-flank-right", "assets/flank_right.jpg", true);

  // 4) Foreground Cursor Trail, Ember Sparks & Click Reticle Ripples
  const fxCanvas = document.getElementById("fx-canvas");
  const fxCtx = fxCanvas ? fxCanvas.getContext("2d") : null;

  function resizeAll() {{
    vw = window.innerWidth;
    vh = window.innerHeight;
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (fxCanvas) {{
      fxCanvas.width = Math.round(vw * dpr);
      fxCanvas.height = Math.round(vh * dpr);
      if (fxCtx) fxCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }}
    if (glLeft) glLeft.resize();
    if (glRight) glRight.resize();
  }}
  resizeAll();
  window.addEventListener("resize", resizeAll, {{ passive: true }});

  const trail = [];
  const sparks = [];
  const ripples = [];
  let lastMouseX = -999, lastMouseY = -999;
  let accumDist = 0;
  const wallLitEl = document.getElementById("bg-wall-lit");
  let wallX = -500, wallY = -500;
  let targetWallX = -500, targetWallY = -500;
  let wallOp = 0, targetWallOp = 0;

  function spawnSpark(x, y, vx, vy, size, life) {{
    if (sparks.length > 120) sparks.shift();
    sparks.push({{ x, y, vx, vy, size, life, maxLife: life }});
  }}

  function calcWallEdgeOpacity(x) {{
    if (vw < 1640) {{
      const edge = Math.max(0, Math.min(1, Math.min(x, vw - x) / 120));
      return 0.72 * edge * edge * (3 - 2 * edge);
    }}
    const centerHalf = Math.min(720, vw * 0.38);
    const distFromCenter = Math.abs(x - vw * 0.5);
    // Smoothly fade lantern light to 0 before reaching the cathedral flanks
    const fadeStart = centerHalf - 120;
    const fadeEnd = centerHalf + 30;
    if (distFromCenter <= fadeStart) return 0.76;
    if (distFromCenter >= fadeEnd) return 0.0;
    const t = (distFromCenter - fadeStart) / (fadeEnd - fadeStart);
    const smooth = 1 - (t * t * (3 - 2 * t));
    return 0.76 * smooth;
  }}

  window.addEventListener("mousemove", e => {{
    const x = e.clientX;
    const y = e.clientY;
    targetNx = (x / Math.max(1, vw)) * 2 - 1;
    targetNy = (y / Math.max(1, vh)) * 2 - 1;
    targetWallX = x;
    targetWallY = y;
    targetWallOp = calcWallEdgeOpacity(x);

    const born = performance.now();
    const previous = trail[trail.length - 1];
    if (previous && born - previous.born > 520) trail.length = 0;
    trail.push({{ x, y, born }});
    if (trail.length > 34) trail.shift();

    if (lastMouseX > -900) {{
      const dx = x - lastMouseX;
      const dy = y - lastMouseY;
      const d = Math.hypot(dx, dy);
      accumDist += d;
      if (accumDist >= 22) {{
        accumDist = 0;
        spawnSpark(
          x + (Math.random() - 0.5) * 4,
          y + (Math.random() - 0.5) * 4,
          (Math.random() - 0.5) * 0.85 - dx * 0.015,
          -0.45 - Math.random() * 0.85,
          1.2 + Math.random() * 1.5,
          0.75 + Math.random() * 0.45
        );
      }}
    }}
    lastMouseX = x;
    lastMouseY = y;
  }}, {{ passive: true }});

  function resetPointer() {{
    targetWallOp = 0;
    lastMouseX = lastMouseY = -999;
    accumDist = 0;
    trail.length = 0;
  }}

  document.addEventListener("mouseleave", resetPointer);
  window.addEventListener("blur", resetPointer);

  window.addEventListener("mousedown", e => {{
    if (e.button !== 0) return;
    ripples.push({{ x: e.clientX, y: e.clientY, r: 3, maxR: 28, life: 1.0 }});
    for (let i = 0; i < 10; i++) {{
      const ang = (Math.PI * 2 * i) / 10 + (Math.random() - 0.5) * 0.4;
      const spd = 1.2 + Math.random() * 2.4;
      spawnSpark(e.clientX, e.clientY, Math.cos(ang) * spd, Math.sin(ang) * spd - 0.5, 1.3 + Math.random() * 1.8, 0.65 + Math.random() * 0.4);
    }}
  }}, {{ passive: true }});

  let clockT = 0;
  function frame(now) {{
    if (document.hidden) {{
      requestAnimationFrame(frame);
      return;
    }}
    clockT += 0.016;
    curNx += (targetNx - curNx) * 0.08;
    curNy += (targetNy - curNy) * 0.08;
    if (wallLitEl) {{
      if (targetWallX > -400) {{
        wallX += (targetWallX - wallX) * 0.14;
        wallY += (targetWallY - wallY) * 0.14;
        wallLitEl.style.setProperty("--wx", wallX.toFixed(1) + "px");
        wallLitEl.style.setProperty("--wy", wallY.toFixed(1) + "px");
      }}
      wallOp += (targetWallOp - wallOp) * 0.10;
      wallLitEl.style.setProperty("--wop", wallOp < 0.004 ? "0" : wallOp.toFixed(3));
    }}

    // Render GLSL Live-Lit Gothic Art Flanks on Widescreen
    if (vw >= 1640) {{
      if (glLeft) glLeft.draw(clockT, curNx, curNy);
      if (glRight) glRight.draw(clockT, curNx, curNy);
    }}

    // Draw Foreground Cursor Trail (visible even on slow mouse movement), Sparks & Click Reticle Ripples
    if (fxCtx) {{
      fxCtx.clearRect(0, 0, vw, vh);

      while (trail.length && now - trail[0].born >= 520) trail.shift();
      if (trail.length >= 2) {{
        fxCtx.save();
        fxCtx.globalCompositeOperation = "lighter";
        fxCtx.lineCap = "round";
        fxCtx.lineJoin = "round";
        for (let i = 1; i < trail.length; i++) {{
          const p0 = trail[i - 1];
          const p1 = trail[i];
          const frac = i / trail.length;
          const life = Math.max(0, 1 - (now - p0.born) / 520);
          const alphaOuter = life * frac * 0.42;
          const alphaCore = life * frac * 0.82;
          if (alphaCore <= 0.01) continue;
          // Soft warm brass outer halo
          fxCtx.strokeStyle = `rgba(226, 152, 52, ${{alphaOuter.toFixed(3)}})`;
          fxCtx.lineWidth = Math.max(1.6, frac * 6.5);
          fxCtx.beginPath();
          fxCtx.moveTo(p0.x, p0.y);
          fxCtx.lineTo(p1.x, p1.y);
          fxCtx.stroke();
          // Crisp golden core thread
          fxCtx.strokeStyle = `rgba(255, 224, 140, ${{alphaCore.toFixed(3)}})`;
          fxCtx.lineWidth = Math.max(0.8, frac * 2.2);
          fxCtx.beginPath();
          fxCtx.moveTo(p0.x, p0.y);
          fxCtx.lineTo(p1.x, p1.y);
          fxCtx.stroke();
        }}
        fxCtx.restore();
      }}

      for (let i = ripples.length - 1; i >= 0; i--) {{
        const rp = ripples[i];
        rp.r += (rp.maxR - rp.r) * 0.20;
        rp.life -= 0.05;
        if (rp.life <= 0) {{ ripples.splice(i, 1); continue; }}
        fxCtx.save();
        fxCtx.strokeStyle = `rgba(226, 179, 70, ${{(rp.life * 0.65).toFixed(3)}})`;
        fxCtx.lineWidth = 1.25;
        fxCtx.beginPath();
        fxCtx.arc(rp.x, rp.y, rp.r, 0, Math.PI * 2);
        fxCtx.stroke();
        fxCtx.restore();
      }}

      if (sparks.length) {{
        fxCtx.save();
        fxCtx.globalCompositeOperation = "lighter";
        for (let i = sparks.length - 1; i >= 0; i--) {{
          const s = sparks[i];
          s.x += s.vx;
          s.y += s.vy;
          s.vx *= 0.96;
          s.vy -= 0.022;
          s.life -= 0.018;
          if (s.life <= 0) {{ sparks.splice(i, 1); continue; }}
          const a = Math.max(0, s.life / s.maxLife);
          const g = fxCtx.createRadialGradient(s.x, s.y, 0, s.x, s.y, s.size * 2.5);
          g.addColorStop(0, `rgba(255, 234, 170, ${{(a * 0.95).toFixed(3)}})`);
          g.addColorStop(0.5, `rgba(226, 152, 54, ${{(a * 0.55).toFixed(3)}})`);
          g.addColorStop(1, "rgba(180, 56, 20, 0)");
          fxCtx.fillStyle = g;
          fxCtx.beginPath();
          fxCtx.arc(s.x, s.y, s.size * 2.5, 0, Math.PI * 2);
          fxCtx.fill();
        }}
        fxCtx.restore();
      }}
    }}

    requestAnimationFrame(frame);
  }}
  requestAnimationFrame(frame);
}})();

// === PROCEDURAL DARKTIDE COGITATOR AUDIO ENGINE (Web Audio API, Zero External Files) ===
(function initDarktideAudio() {{
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  const menu=document.getElementById("sound-menu"), sfxBtn=document.getElementById("btn-sfx-toggle");
  const visual=document.getElementById("visual-on");
  const channels=["effects","alert"].map((key,i)=>({{
    flag:i?"sound":"effects", level:key+"_volume",
    on:document.getElementById(key+"-on"), slider:document.getElementById(key+"-level"),
    output:menu.querySelector('output[for="'+key+'-level"]')
  }}));
  let legacy=true;
  try {{legacy=localStorage.getItem("dt_sfx_enabled")!=="0";}}catch{{}}
  if(alertPrefs.sound===undefined && alertPrefs.effects===undefined && !legacy)
    saveAlerts({{sound:false,effects:false}});
  let ctx=null;
  const level=i=>channels[i].on.checked ? Number(channels[i].slider.value)/100 : 0;
  async function withAudio(play,channel=0) {{
    if (!AudioCtx || !level(channel)) return;
    try {{
      if (!ctx || ctx.state === "closed") {{
        ctx = new AudioCtx();
        ctx.addEventListener("statechange", syncBtn);
      }}
      const c = ctx;
      if (c.state !== "running") await c.resume();
      if (level(channel) && ctx === c && c.state === "running") {{
        play(c);
      }}
    }} catch {{
      // The next click can retry if audio is blocked or interrupted.
    }}
    syncBtn();
  }}

  function syncBtn() {{
    const enabled=!!(level(0)||level(1));
    document.getElementById("ico-sfx-on").classList.toggle("hidden", !enabled);
    document.getElementById("ico-sfx-off").classList.toggle("hidden", enabled);
    sfxBtn.style.color=enabled?"var(--gold)":"var(--muted)";
    for(const ch of channels){{
      ch.slider.disabled=!ch.on.checked;
      ch.output.textContent=ch.slider.value+"%";
    }}
  }}
  function syncSettings(){{
    for(const ch of channels){{
      ch.on.checked=alertPrefs[ch.flag]??legacy;
      if(!ch.dragging) ch.slider.value=alertPrefs[ch.level]??100;
    }}
    visual.checked=alertPrefs.visual!==false;
    syncBtn();
  }}
  syncSettings();

  // Short damped contacts. The slider is shared, the transient is specific to each control.
  const contacts = new Map();
  const profiles = {{
    tab:[365,.013,.048,.007,.14], select:[272,.021,.074,.012,.24],
    open:[202,.028,.086,.036,.42], close:[168,.025,.072,.022,.28],
    lock:[318,.024,.098,.046,.63], scan:[482,.092,.34,.108,.79]
  }};
  let lastTap=-1, previous=-1;
  function contact(c,kind,channel=0) {{
    if(!level(channel) || (!channel && c.currentTime-lastTap<.065))return;
    if(!channel)lastTap=c.currentTime;
    previous=(previous+1+Math.floor(Math.random()*3))%4;
    const key=c.sampleRate+"/"+kind+previous;
    const [base,decay,peak,gap,second]=profiles[kind];
    if(!contacts.has(key)){{
      const sr=c.sampleRate;
      const buf=c.createBuffer(1,Math.ceil((gap+decay*6)*sr),sr);
      const data=buf.getChannelData(0);
      function hit(offset,weight,f){{
        const begin=Math.round(sr*offset);
        let seed=(previous+9)*314159+begin;
        const random=()=>{{seed=(Math.imul(1664525,seed)+1013904223)>>>0;return seed/2147483648-1;}};
        const force=new Float32Array(Math.ceil(sr*.027));
        let low=0;
        for(let n=0;n<force.length;n++){{
          const t=n/sr;
          low+=.38*(random()-low);
          force[n]=(low*.85+Math.exp(-t/.00052))*Math.exp(-t/.0034)*(1-Math.exp(-t/.00019));
        }}
        for(const [ratio,amp,damp] of [[.71,.36,.7],[1,.93,1],[1.84,.61,.63],[3.48,.45,.41],[5.7,.31,.26],[8.28,.19,.17]]){{
          const omega=2*Math.PI*f*ratio/sr;
          const r=Math.exp(-1/(decay*damp*sr)), a=2*Math.cos(omega)*r, b=r*r;
          const drive=Math.sin(omega)*weight*amp;
          let u=0,v=0;
          for(let n=0;n+begin<data.length;n++){{
            const y=(n<force.length?force[n]*drive:0)+a*u-b*v;
            data[n+begin]+=y;
            v=u;u=y;
          }}
        }}
      }}
      hit(0,1,base);
      hit(gap,second,base*1.26);
      let max=.0001;
      for(const v of data)max=Math.max(max,Math.abs(v));
      for(let i=0;i<data.length;i++)data[i]*=peak/max*Math.min(1,(data.length-1-i)/128);
      contacts.set(key,buf);
    }}
    const src=c.createBufferSource(),gain=c.createGain();
    src.buffer=contacts.get(key);
    src.playbackRate.value=.977+Math.random()*.046;
    gain.gain.value=level(channel)*(.93+Math.random()*.07);
    src.connect(gain);gain.connect(c.destination);
    src.onended=()=>{{src.disconnect();gain.disconnect();}};
    src.start();
  }}
  function playSelect(c){{contact(c,"select");}}
  function playTab(c){{contact(c,"tab");}}
  function playModal(c,opening){{contact(c,opening?"open":"close");}}
  function playConfirm(c){{contact(c,"lock");}}
  function playScanFallback(c){{contact(c,"scan",1);}}


  let scanSoundBuffer = null;
  function playScanNotification(c) {{
    if (!scanSoundBuffer) {{
      scanSoundBuffer = fetch(new URL("assets/arsenal-chime.wav", document.baseURI))
        .then(response => {{ if (!response.ok) throw new Error("Bildirim sesi yüklenemedi"); return response.arrayBuffer(); }})
        .then(bytes => c.decodeAudioData(bytes))
        .catch(error => {{ scanSoundBuffer = null; throw error; }});
    }}
    scanSoundBuffer.then(buffer => {{
      if (!level(1) || ctx !== c || c.state !== "running") return;
      const source = c.createBufferSource();
      const volume = c.createGain();
      source.buffer = buffer;
      volume.gain.value = level(1);
      source.connect(volume); volume.connect(c.destination);
      source.start();
      document.getElementById("btn-sfx-toggle")?.setAttribute("data-notification-audio", "playing");
    }}).catch(() => {{
      document.getElementById("btn-sfx-toggle")?.setAttribute("data-notification-audio", "fallback");
      if (level(1) && ctx === c && c.state === "running") playScanFallback(c);
    }});
  }}

  document.addEventListener("darktide:automatic-scan", async event => {{
    if (!level(1)) return;
    try {{
      const response = await fetch("/api/scan-sound", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json", "X-Panel-Token": window.PANEL_TOKEN }},
        body: JSON.stringify({{ scan: event.detail }})
      }});
      if (!response.ok) throw new Error("Bildirim sesi oynatılamadı");
      document.getElementById("btn-sfx-toggle")?.setAttribute("data-notification-audio", "native");
    }} catch {{
      void withAudio(playScanNotification,1);
    }}
  }});

  window.addEventListener("arsenal:audio",syncSettings);
  for(const [i,ch] of channels.entries()){{
    ch.on.onchange=()=>{{
      if(ch.on.checked && ch.slider.value==="0") ch.slider.value=100;
      syncBtn();
      saveAlerts({{[ch.flag]:ch.on.checked,[ch.level]:Number(ch.slider.value)}});
      if(!i) void withAudio(playConfirm);
    }};
    ch.slider.oninput=()=>{{ch.dragging=true;syncBtn();}};
    ch.slider.onchange=()=>{{
      ch.dragging=false;
      saveAlerts({{[ch.level]:Number(ch.slider.value)}});
      if(!i) void withAudio(playConfirm);
    }};
  }}
  visual.onchange=()=>saveAlerts({{visual:visual.checked}});
  function positionMenu(){{
    const r=sfxBtn.getBoundingClientRect();
    menu.style.top=(r.bottom+7)+"px";
    menu.style.left=Math.max(10,Math.min(innerWidth-10,r.right)-menu.offsetWidth)+"px";
    menu.style.maxHeight=Math.max(60,innerHeight-r.bottom-17)+"px";
  }}
  function showMenu(open){{
    menu.classList.toggle("hidden",!open);
    sfxBtn.setAttribute("aria-expanded",String(open));
    if(open)positionMenu();
  }}
  sfxBtn.onclick=()=>showMenu(menu.classList.contains("hidden"));
  addEventListener("resize",()=>{{if(!menu.classList.contains("hidden"))positionMenu();}});
  document.addEventListener("click",e=>{{if(!e.target.closest("#sound-menu,#btn-sfx-toggle"))showMenu(false);}});
  document.addEventListener("keydown",e=>{{
    if(e.key==="Escape"&&!menu.classList.contains("hidden")){{showMenu(false);sfxBtn.focus();}}
  }});

  // No hover sound: keep the panel quiet while watching on the other screen.
  document.addEventListener("click", e => {{
    if (e.target.closest("#btn-sfx-toggle, button:disabled")) return;
    if (e.target.closest("#btn-save-targets, #btn-save-token, #btn-add-w, #btn-add-c, #btn-copy-snippet")) {{
      void withAudio(playConfirm);
      return;
    }}
    if (e.target.closest("#btn-open-targets, #btn-open-token, #btn-open-auto")) {{
      void withAudio(c => playModal(c, true));
      return;
    }}
    if (e.target.closest("[data-close]")) {{
      void withAudio(c => playModal(c, false));
      return;
    }}
    if (e.target.closest(".cls-tab, .seg-btn, .subtab")) {{
      void withAudio(playTab);
      return;
    }}
    if (e.target.closest("tr.row-click, button")) {{
      void withAudio(playSelect);
    }} else if (ctx?.state !== "running") {{
      void withAudio(()=>{{}});
    }}
  }}, true);
}})();
startLanguage();
syncDetails();
dropExpired();
</script>
</body>
</html>
"""


def run_watch(force_web=False, open_browser=False, test_toast=False, silent_toast=False, automatic=False):
    with scan_lock():
        return _run_watch_unlocked(force_web, open_browser, test_toast, silent_toast, automatic)


def _run_watch_unlocked(force_web=False, open_browser=False, test_toast=False, silent_toast=False, automatic=False):
    dump_db = load_json_safe(DUMP_DB_PATH)
    snap = load_json_safe(SNAPSHOT_PATH)
    primary_inventory = bool(snap)
    if not snap:
        snap = load_json_safe(SNAPSHOT_PATH, fallback_bak=True)
    state = load_json_safe(STATE_PATH)

    now = datetime.now()
    cur_hour_key = now.strftime("%Y-%m-%d %H")
    cur_hour_label = now.strftime("%H:00")

    snap_chars = snap.get("characters", {}) or {}
    for character in snap_chars.values():
        for owned in character.get("inventory_weapons") or []:
            if owned.get("item_id") in dump_db.get("items", {}):
                owned["name"] = dump_db["items"][owned["item_id"]]
    legacy_ids = (state.get("web_roster") or {}).get("members") or (state.get("account_balances") or {}).get("ids", [])
    game_chars = roster_snapshot(snap)
    if not legacy_ids:
        # An old history may contain multiple accounts. Bind only overlapping IDs.
        seen = {slot.split("/",1)[0] for slot in state.get("seen_offers",{}) if "/" in slot}
        legacy_ids = seen.intersection(game_chars) or seen or game_chars
    if not set(game_chars).intersection((state.get("web_roster") or {}).get("members", {})):
        state.pop("web_roster", None)

    snap_chars = roster_snapshot(snap, state)
    mod_fresh_count = sum(store_deadline((c.get("stores") or {}).get(key)) > now.timestamp()
                          for c in snap_chars.values() for key in STORE_KEYS)

    # A fresh web request is authoritative; snapshots are an explicitly stale fallback.
    use_mod = bool(mod_fresh_count)
    source_code = "MOD"
    source_label = "Oyun Modu (Güncel)"
    warning_msg = ""
    scanned_at = snap.get("updated_at") or now.strftime("%Y-%m-%d %H:%M:%S")
    active_chars = snap_chars

    if not use_mod:
        source_code = "MOD_STALE"
        source_label = "Oyun Modu (Son Kayıt)"
    # Use a dated last-known inventory even if the web request failed.
    if source_code not in ("WEB_API", "WEB_PARTIAL"):
        active_chars = {cid: {**c, "inventory_weapons": c.get("inventory_weapons", []) if inventory_has_snapshot(c, "inventory_weapons") else [], "inventory_curios": c.get("inventory_curios", []) if inventory_has_snapshot(c, "inventory_curios") else []} for cid, c in active_chars.items()}

    import arsenal_link
    active_chars, linked = arsenal_link.merged(active_chars,sys.modules[__name__])
    if linked:
        source_code,source_label="WEB_API","Atoma"
        scanned_at=max(str(store.get("scanned_at","")) for c in active_chars.values() for store in c["stores"].values() if store_deadline(store)>time.time())
    profile = select_profile(active_chars, legacy_ids)
    if profile != state.get("profile", "primary"):
        for key in ("account_balances","seen_offers","last_auto_scan","last_auto_matches","last_toast_sig","alert_hour"):
            state.pop(key, None)
    state["profile"] = profile
    state["profile_members"] = profile_members(active_chars)
    state["game_members"] = profile_members(game_chars)
    state["version"] = APP_VERSION
    targets = {"weapons": [], "curios": []}
    wallets, wallet_time = {}, ""
    if profile:
        target_path = profile_targets(profile)
        if os.path.exists(target_path):
            with open(target_path,encoding="utf8") as f:
                targets = json.load(f)
        if normalize_stamina_targets(targets):
            save_json_atomic(target_path, targets)
        if set(game_chars).intersection(active_chars):
            wallets, wallet_time = account_balances(snap, state)
        roster = snap.get("roster") or {}
        if (primary_inventory and set(snap_chars) == set(active_chars) == set(game_chars)
                and all(game_chars[cid].get("archetype")==c.get("archetype")==active_chars[cid].get("archetype")
                        for cid,c in snap_chars.items())):
            stamp = roster.get("updated_at") if roster.get("ids") else None
            targets, _ = auto_prune_completed_targets(targets, snap_chars, target_path, stamp)
    else:
        active_chars, snap_chars = {}, {}

    checked = time.time()
    valid = {}
    missing = []
    for cid, c in active_chars.items():
        for key, label in zip(STORE_KEYS, ("Armoury", "Melk")):
            end = store_deadline((c.get("stores") or {}).get(key))
            if end > checked:
                valid[cid, key] = end
            else:
                missing.append(f'{c.get("name") or c.get("archetype")} / {label}')
    if not valid and source_code in ("MOD","MOD_STALE","WEB_API","WEB_PARTIAL"):
        source_code = "MOD_STALE"
        source_label = "Oyun Modu (Son Kayıt)"
        warning_msg = "Mağaza kaydı eski. Güncel teklifler için yeniden eşitle." if snap_chars else "Oyun verisi bekleniyor"
    elif missing and source_code in ("MOD","WEB_API","WEB_PARTIAL"):
        warning_msg = "Taranamayan mağazalar: " + ", ".join(missing) + ". Yalnızca taranan mağazalar listeleniyor."
        if source_code == "WEB_API":
            source_code, source_label = "WEB_PARTIAL", "Atoma"
        elif source_code == "MOD":
            source_label = "Oyun Modu (Kısmi Tarama)"
    if source_code not in ("WEB_API", "WEB_PARTIAL"):
        scanned_at = max((str(active_chars[cid]["stores"][key].get("scanned_at") or "")
                          for cid, key in valid), default="") or scanned_at
    # Evaluate every operative & classify items
    all_targets = []
    class_rows = []
    review_count = record_unknowns(dump_db,active_chars.values())
    coverage = {"wallet_time":wallet_time, "total":len(active_chars),"last":scanned_at,"review":review_count,
                "armoury":[end for (_,k),end in valid.items() if k==STORE_KEYS[0]],
                "melk":[end for (_,k),end in valid.items() if k==STORE_KEYS[1]],
                "inventory":sum(inventory_has_snapshot(c,"inventory_curios") and inventory_has_snapshot(c,"inventory_weapons") for c in snap_chars.values())}
    tier_order = {"target": 0, "weapon": 1, "curio": 2, "near": 3, "unknown": 4, "alt": 5, "dim": 6}

    for cid, character in in_character_order(active_chars, snap).items():
        c = dict(character, character_id=cid)
        arch = str(c.get("archetype") or "")
        cls_label = CLASS_META.get(arch, (arch.capitalize(), 99))[0]
        char_name = str(c.get("name") or "")
        level = int(c.get("level") or 0)
        inv_w = c.get("inventory_weapons", [])
        inv_c = c.get("inventory_curios", [])
        stores = c.get("stores") or {}

        items_out = []
        for store_key, store_short in (("Armoury_Exchange", "Armoury"), ("Sire_Melk", "Melk")):
            sdata = stores.get(store_key) or {}
            if (c["character_id"], store_key) not in valid:
                continue
            deadline = valid[c["character_id"], store_key]
            badges = offer_badges(state, c["character_id"], store_key, sdata, deadline)
            occurrences = {}
            for g, is_new in zip(sdata.get("gems") or [], badges):
                gtype = g.get("type")
                name = str(g.get("name") or "")
                price_str = format_price(g.get("price"), g.get("currency"), store_key)
                missing_amount = missing_funds(g.get("price"),g.get("currency"),store_key,wallets)
                cost_info = dict(offer_key=offer_key(c["character_id"], store_key, deadline, g, occurrences),
                                 owner_id=str(c.get("character_id") or ""),
                                 low_funds=bool(missing_amount),
                                 shortfall=format_price(missing_amount,g.get("currency"),store_key) if missing_amount else "")

                if gtype == "CURIO":
                    ms = str(g.get("main_stat") or "")
                    pwr = int(g.get("power") or 0)
                    stat_str = format_short_stat(ms, pwr)
                    is_mc, mc_note = is_max_cap_curio(ms, pwr)
                    interim = interim_curio(ms, pwr, inv_c, arch, targets)
                    t_res, t_note = match_curio_target(arch, ms, pwr, targets, inv_c)
                    if t_res == "target":
                        tier, note = "target", t_note
                    elif t_res == "owned":
                        tier, note = "dim", t_note
                    elif interim:
                        tier, note = interim
                    else:
                        tier = "curio" if is_mc else "dim"
                        note = mc_note

                    st_cnt, st_str, st_title = compute_star_info("Curio", is_max_cap=is_mc, power=0 if interim or "stamina" in ms.lower() else pwr)
                    entry = {
                        "store_short": store_short,
                        "kind": "Curio", "arch": arch,
                        "weapon_type": "GADGET",
                        "name": name,
                        "stat": stat_str,
                        "price": price_str, **cost_info,
                        "tier": tier,
                        "note": note,
                        "stars": st_cnt,
                        "star_str": st_str,
                        "star_title": st_title,
                        "power": pwr,
                        "rarity": int(g.get("rarity") or 0),
                        "perks": g.get("perks") or [],
                        "blessings": [],
                        "stats": [],
                    }
                    entry.update(is_new=is_new, expires=deadline)
                    items_out.append(entry)
                    if tier == "target":
                        all_targets.append({**entry, "class_label": cls_label, "char_name": char_name})

                elif gtype == "WEAPON":
                    stats = g.get("stats") or []
                    if len(stats) != 5 or not all(isinstance(x,dict) and type(x.get("max")) in (int,float) and 0 < x["max"] <= 100 for x in stats):
                        continue
                    item_id = g.get("item_id") or ""
                    low = min(stats, key=lambda x:x["max"])
                    items_out.append(dict(store_short=store_short, kind="Silah", arch=arch,
                        item_id=item_id, name=dump_db.get("items",{}).get(item_id,name),
                        weapon_type=g.get("weapon_type",""), stat=f"{low.get('name') or '—'} {low['max']}%",
                        stats=stats, compare=comparison(name,item_id,stats,inv_w) if all(s.get("name") for s in stats) else {}, price=price_str, **cost_info, tier="dim", note="—", stars=0, star_str="", star_title="",
                        perks=g.get("perks") or [], blessings=g.get("blessings") or [], rarity=g.get("rarity") or 0,
                        total_potential=sum(x["max"] for x in stats), base_level=g.get("base_level") or 0,
                        is_new=is_new, expires=deadline))
                elif gtype == "GOD_ROLL":
                    item_id = g.get("item_id") or ""
                    if not str(item_id).startswith("content/items/weapons/player/"):
                        item_id = ""
                    family, _ = resolve(name, dump_db, item_id)
                    name = dump_db.get("items", {}).get(item_id, name)
                    ds = str(g.get("dump_stat") or "")
                    dv = roll_value(g.get("dump_val"))
                    if not dv or not ds.strip():
                        continue
                    stat_str = f"{ds} {dv}%"
                    is_good_dump, d_note = check_weapon_dump(name, ds, dump_db, item_id, g.get("stats"))
                    t_res, t_note = match_weapon_target(arch, name, ds, targets, inv_w, item_id) if family else (None, None)
                    if t_res == "target":
                        tier, note = "target", t_note
                    elif t_res == "owned":
                        tier, note = "dim", t_note
                    else:
                        if weapon_in_inventory(name, ds, inv_w, min_dump_val=dv, item_id=item_id):
                            tier, note = "dim", "✓ Envanterde Var"
                        elif is_good_dump is None:
                            tier, note = "unknown", d_note
                        elif is_good_dump:
                            if dv > 60 and weapon_in_inventory(name, ds, inv_w, min_dump_val=60, item_id=item_id):
                                tier, note = "weapon", "Envanterden Yüksek Roll"
                            else:
                                tier, note = "weapon", d_note
                        else:
                            tier, note = ("alt" if dv >= 60 else "dim"), d_note

                    owned_caps = comparison(name, item_id, g.get("stats"), inv_w)
                    offered = {st["name"]: st.get("max") for st in g.get("stats") or []}
                    upgrade = (len(owned_caps) == 5 and offered.keys() == owned_caps.keys()
                               and all(type(n) in (int,float) and 0 < n <= 100 for n in (*offered.values(), *owned_caps.values()))
                               and all(offered[k] >= v for k,v in owned_caps.items()) and offered != owned_caps)
                    st_cnt, st_str, st_title = compute_star_info("Silah", dump_val=dv)
                    if dv == 61 and "Nadir" not in note:
                        note = f"Nadir (%61) • {note}"
                    elif dv >= 62 and "Aşırı Nadir" not in note:
                        note = f"Aşırı Nadir (%62) • {note}"
                    entry = {
                        "store_short": store_short,
                        "kind": "Silah",
                        "item_id": item_id,
                        "recommended": is_good_dump,
                        "compare": owned_caps, "upgrade": upgrade,
                        "arch": arch, "mark": extract_mark(name), "dump": ds,
                        "pattern": family["patterns"][0] if family else "",
                        "weapon_type": g.get("weapon_type", ""),
                        "name": name,
                        "stat": stat_str,
                        "price": price_str, **cost_info,
                        "tier": tier,
                        "note": note,
                        "stars": st_cnt,
                        "star_str": st_str,
                        "star_title": st_title,
                        "stats": g.get("stats") or [],
                        "perks": g.get("perks") or [],
                        "blessings": g.get("blessings") or [],
                        "total_potential": int(g.get("total_potential") or (320 + dv)),
                        "base_level": int(g.get("base_level") or 0),
                        "rarity": int(g.get("rarity") or 0),
                    }
                    entry.update(is_new=is_new, expires=deadline)
                    items_out.append(entry)
                    if tier == "target":
                        all_targets.append({**entry, "class_label": cls_label, "char_name": char_name})

        items_out.sort(key=lambda x: (tier_order.get(x["tier"], 9), -int(x.get("stars", 0)), 0 if x["store_short"] == "Armoury" else 1, x["name"]))
        class_rows.append({
            "id": arch,
            "character_id": str(c.get("character_id") or ""),
            "label": cls_label,
            "char_name": char_name,
            "level": level,
            "true_level": c.get("true_level"),
            "items": items_out,
        })

    state.pop("history", None)
    if automatic and state.get("alert_hour") != cur_hour_key and source_code in ("MOD", "WEB_API", "WEB_PARTIAL"):
        state["alert_hour"] = cur_hour_key
        state["last_auto_scan"] = str(time.time_ns())
        state["last_auto_matches"] = bool(all_targets)

    payload = {
        "targets": all_targets,
        "classes": class_rows,
        "wallets": wallets,
        "targets_config": targets,
        "coverage": coverage,
        "curio_progress": curio_target_progress(targets, snap_chars),
        "weapon_catalog": build_weapon_catalog(dump_db, [*snap_chars.values(), *active_chars.values()]),
        "meta": {
            "profile": profile,
            "hour_label": cur_hour_label,
            "scanned_at": scanned_at,
            "source_code": source_code,
            "source_label": source_label,
            "warning": warning_msg,
            "auto_scan": state.get("last_auto_scan", ""),
            "auto_matches": state.get("last_auto_matches", False),
        },
    }

    html_content = build_offline_html(payload)
    tmp_html = f"{HTML_OUT_PATH}.{os.getpid()}.tmp"
    with open(tmp_html, "w", encoding="utf-8") as f:
        f.write(html_content)
    os.replace(tmp_html, HTML_OUT_PATH)

    state["last_run_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    state["last_source"] = source_code
    save_json_atomic(STATE_PATH, state)
    log(f"Run OK | source={source_code} | targets={len(all_targets)} | classes={len(class_rows)}")

    if open_browser:
        webbrowser.open("file:///" + HTML_OUT_PATH.replace("\\", "/"))

    print(f"OK | Kaynak: {source_label} | Hedef Eşya: {len(all_targets)} | HTML: {HTML_OUT_PATH}")
    return 0 if source_code in ("WEB_API", "WEB_PARTIAL", "MOD") else 1


