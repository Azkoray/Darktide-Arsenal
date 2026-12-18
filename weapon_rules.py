"""Shared ID, family and mark resolution for offers and the target picker."""
import re


def normalize(s):
    s = str(s or "").lower().replace("’", "'").replace("&", " and ")
    s = s.replace("dueling", "duelling").replace("double-barreled", "double-barrelled")
    return " ".join(re.sub(r"\bmk\.?\s*([a-z0-9]+)\b", r"mk \1", s).split())


def extract_mark(s):
    m = re.search(r"\bmk ([a-z0-9]+)\b", normalize(s))
    return m[1] if m else ""


def resolve(name, db, item_id=""):
    if item_id:
        name = db.get("items", {}).get(item_id)
        if not name:
            return None, []
    low = normalize(name)
    mark = extract_mark(low)
    for family in db.get("rules", []):
        if not any(re.search(r"(?<!\w)" + re.escape(normalize(p)) + r"(?!\w)", low)
                   for p in family["patterns"]):
            continue
        for override in db.get("mark_rules", []):
            if mark in override["marks"] and family["patterns"][0] in override["patterns"]:
                return family, override["dumps"]
        return family, family["dumps"]
    return None, []


def check_weapon_dump(weapon_name, dump_stat, dump_db, item_id="", stats=()):
    _, choices = resolve(weapon_name, dump_db, item_id)
    available = {normalize(s.get("name")) for s in stats or () if isinstance(s, dict)}
    if len(available) == 5:
        choices = [s for s in choices if normalize(s) in available]
    if not choices or not dump_stat:
        return None, "Henüz değerlendirilmedi"
    if normalize(dump_stat) in map(normalize, choices):
        return True, "Önerilen Dump"
    return False, "Önerilen Dump: " + " / ".join(choices)


def eligible_weapon(item):
    """Exclude starter equipment in old snapshots and newly tagged items."""
    return (isinstance(item, dict) and not item.get('is_starter')
            and str(item.get('empower', '')).strip() not in ('0', '0.0'))


def same_variant(name, item_id, owned):
    if not eligible_weapon(owned):
        return False
    other = owned.get("item_id") or ""
    if item_id and other.startswith("content/items/weapons/player/"):
        return item_id == other
    def key(label):
        return sorted(re.findall("[a-z0-9]+", normalize(label)))
    return bool(name) and key(name) == key(owned.get("name"))


def comparison(name, item_id, stats, inventory):
    """Only compare the same mark and five actual matching stats."""
    labels = {s["name"] for s in stats or []}
    if len(labels) != 5:
        return {}
    variants = []
    for owned in inventory or []:
        if not same_variant(name, item_id, owned):
            continue
        caps = {s.get("name"): s.get("max") for s in owned.get("stats") or []}
        if caps.keys() == labels and all(isinstance(n, (float,int)) for n in caps.values()):
            variants.append(caps)
    return max(variants, key=lambda caps: sum(caps.values()), default={})
