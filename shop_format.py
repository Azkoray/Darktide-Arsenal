import base64
import ctypes
import ctypes.wintypes
import json
import os
import re
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def dpapi_protect(raw_bytes):
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
    blob_in = _DATA_BLOB(len(raw_bytes), buf)
    blob_out = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x01
    if not crypt32.CryptProtectData(ctypes.byref(blob_in), "DarktideAtomaToken", None, None, None, 0x01, ctypes.byref(blob_out)):
        raise OSError("Windows DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def dpapi_unprotect(enc_bytes):
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
    blob_in = _DATA_BLOB(len(enc_bytes), buf)
    blob_out = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out)):
        raise OSError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _jwt_exp(token):
    """Extract numeric 'exp' (unix seconds) from a JWT without verifying signature."""
    try:
        parts = str(token or "").split(".")
        if len(parts) < 2:
            return None
        pad = "=" * ((4 - len(parts[1]) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + pad).decode("utf-8", "ignore"))
        exp = payload.get("exp")
        return int(exp) if exp is not None else None
    except Exception:
        return None


API_BASE = "https://bsp-td-prod.atoma.cloud"
AUTH_REFRESH_URL = "https://login.shr-prod-identity.fatshark.services/queue/refresh"

STAT_NAME_MAP = {
    "dps": "Damage",
    "dmg": "Damage",
    "damage": "Damage",
    "armor_pierce": "Penetration",
    "armor_penetration": "Penetration",
    "penetration": "Penetration",
    "finesse": "Finesse",
    "crit_bonus": "Critical Bonus",
    "critical_bonus": "Critical Bonus",
    "crit": "Critical Bonus",
    "mobility": "Mobility",
    "defences": "Defences",
    "defence": "Defences",
    "defense": "Defences",
    "first_target": "First Target",
    "cleave_damage": "Cleave Damage",
    "cleave_targets": "Cleave Targets",
    "cleave_efficiency": "Cleave Efficiency",
    "crowd_control": "Crowd Control",
    "shredder": "Shredder",
    "stability": "Stability",
    "ammo": "Ammo",
    "reload_speed": "Reload Speed",
    "stopping_power": "Stopping Power",
    "power_output": "Power Output",
    "collateral": "Collateral",
    "range": "Range",
    "thermal_resistance": "Thermal Resistance",
    "charge_rate": "Charge Rate",
    "charge_speed": "Charge Rate",
    "warp_resistance": "Warp Resistance",
    "warp_charge": "Warp Resistance",
    "quell_speed": "Quell Speed",
    "blast_radius": "Blast Radius",
    "burn": "Burn",
    "cloud_radius": "Cloud Radius",
    "heat_management": "Heat Management",
    "capacity": "Capacity",
    "melee_damage": "Melee Damage",
    "arc_efficiency": "Arc Efficiency",
    "control": "Crowd Control",
    "stopping": "Stopping Power",
    "cleave": "Cleave Damage",
    "power": "Stopping Power",
    "impact": "Impact",
}

def _normalize_stat_label(raw_name, loc_dict=None):
    if not raw_name:
        return "Unknown"
    raw_s = str(raw_name).strip()
    if loc_dict and raw_s in loc_dict:
        entry = loc_dict[raw_s]
        if isinstance(entry, dict) and entry.get("display_name"):
            return entry["display_name"]
    s = raw_s.lower()
    for suffix in ("_stat", "_modifier", "_value"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
    for key in sorted(STAT_NAME_MAP.keys(), key=len, reverse=True):
        if s == key or s.endswith("_" + key) or ("_" + key + "_") in s:
            return STAT_NAME_MAP[key]
    parts = [p for p in re.split(r"[_\s]+", s) if p and p not in ("weapon", "melee", "ranged", "bespoke")]
    return " ".join(p.capitalize() for p in parts) if parts else raw_s


def _preview_max_stats(base_stats, loc_dict=None, expertise_stat_increases=None):
    """Exact port of Darktide scripts/utilities/items.lua Items.preview_stats_change."""
    if not base_stats or len(base_stats) != 5:
        return []
    filled = []
    raw_sum = 0.0
    for st in base_stats:
        frac = float(st.get("value", 0))
        raw_sum += frac
        cur_pct = min(100, int(round(frac * 100.0, 6) + 0.5))
        filled.append({"name": st.get("name", ""), "cur": cur_pct, "value": round(frac * 100.0, 6)})

    # Exact port of Items.total_stats_value: sum raw fractions first, then round
    cur_total = int(round(raw_sum * 100.0, 6) + 0.5)
    remaining = max(0, 380 - cur_total)
    max_stat = 80

    inc_map = {}
    if isinstance(expertise_stat_increases, list):
        for inc in expertise_stat_increases:
            if isinstance(inc, dict) and inc.get("name") is not None:
                inc_map[inc["name"]] = float(inc.get("value", 0))

    min_inc = None
    if inc_map:
        for st in filled:
            if int(st["value"] + 0.5) < max_stat and st["name"] in inc_map:
                v = inc_map[st["name"]]
                min_inc = v if min_inc is None else min(min_inc, v)

    trait_indices = []
    round_indices = []
    for i, st in enumerate(filled):
        below_cap = int(st["value"] + 0.5) < max_stat
        if below_cap:
            trait_indices.append(i)
        if inc_map and min_inc is not None:
            if below_cap and inc_map.get(st["name"]) == min_inc:
                round_indices.append(i)
        elif below_cap:
            round_indices.append(i)

    if not round_indices:
        round_indices = list(trait_indices)

    guard = 0
    while remaining > 0 and trait_indices and guard < 400:
        guard += 1
        to_remove = []
        for idx in round_indices:
            if int(filled[idx]["value"] + 0.5) < max_stat:
                filled[idx]["value"] = round(filled[idx]["value"] + 1.0, 6)
                remaining -= 1
            else:
                to_remove.append(idx)
            if remaining <= 0:
                break
        for idx in to_remove:
            if idx in trait_indices:
                trait_indices.remove(idx)
        round_indices = list(trait_indices)

    out = []
    for st in filled:
        v = min(100, int(st["value"] + 0.5))
        out.append({"name": _normalize_stat_label(st["name"], loc_dict), "cur": st["cur"], "max": v})
    return out


def _pretty_item_name(item_id, master_items=None, loc_dict=None):
    if loc_dict and item_id in loc_dict:
        entry = loc_dict[item_id]
        if isinstance(entry, dict) and entry.get("display_name"):
            return entry["display_name"]
    if master_items and item_id in master_items:
        meta = master_items[item_id]
        dn = meta.get("display_name") or ""
        if loc_dict and dn and dn in loc_dict:
            entry = loc_dict[dn]
            if isinstance(entry, dict) and entry.get("display_name"):
                return entry["display_name"]
            if isinstance(entry, str):
                return entry
        dev = meta.get("dev_name") or ""
        if dev and not dev.startswith("loc_") and dev.upper() != "DEV WIP":
            return dev
    tail = item_id.split("/")[-1]
    tail = re.sub(r"_m(\d+)$", r" Mk \1", tail)
    tail = tail.replace("_p1", "").replace("_p2", "").replace("_p3", "")
    return " ".join(w.capitalize() for w in tail.split("_") if w)


def _extract_curio_main_stat(overrides):
    """Exact port of Darktide scripts/settings/buff/gadget_buff_templates.lua."""
    traits = overrides.get("traits") or []
    for tr in traits:
        tid = str(tr.get("id", "")).lower()
        val = tr.get("value")
        if "toughness" in tid:
            if val is not None and float(val) <= 1.0:
                pct = int(round((0.05 + 0.15 * float(val)) * 100.0))
            else:
                pct = int(round(float(val or 16)))
            return f"+{pct}% Maximum Toughness"
        if "health" in tid:
            if val is not None and float(val) <= 1.0:
                pct = int(round((0.05 + 0.20 * float(val)) * 100.0))
            else:
                pct = int(round(float(val or 20)))
            return f"+{pct}% Maximum Health"
        if "stamina" in tid and "regen" not in tid:
            # SteppedRangeBuff rounds to hundredths before selecting 1/2/3.
            try:
                fv = float(val)
            except (TypeError,ValueError):
                return "Stamina"
            if 0 <= fv <= 1:
                pct = int(fv * 100 + 0.5)
                sta = 3 if pct >= 75 else (2 if pct >= 25 else 1)
            elif fv in (2,3):
                sta = int(fv)
            else:
                return "Stamina"
            return f"+{sta} Maximum Stamina"
        if "wound" in tid or "extra_max_amount_of_wounds" in tid:
            return "+1 Wound"
    return "Curio"


def _extract_perks_and_blessings(overrides, loc_dict=None, is_curio=False):
    loc = loc_dict or {}
    perks_out = []
    for p in overrides.get("perks") or []:
        pid = str(p.get("id") or "")
        tier = int(p.get("rarity") or 0)
        entry = loc.get(pid)
        label = ""
        if isinstance(entry, dict):
            raw_desc = str(entry.get("description") or entry.get("display_name") or "")
            label = re.sub(r"\{[^}]+\}\s*", "", raw_desc).strip(" .:")
        elif isinstance(entry, str):
            label = re.sub(r"\{[^}]+\}\s*", "", entry).strip(" .:")
        if not label and pid:
            tail = pid.split("/")[-1]
            tail = re.sub(r"^(wield_increase_|wield_reduce_|trait_gadget_|wield_)", "", tail)
            label = tail.replace("_", " ").strip().title()
        if label:
            perks_out.append({"name": label, "tier": tier})

    blessings_out = []
    if not is_curio:
        for tr in overrides.get("traits") or []:
            tid = str(tr.get("id") or "")
            if "gadget_inate_trait" in tid:
                continue
            tier = int(tr.get("rarity") or 0)
            entry = loc.get(tid)
            label = ""
            if isinstance(entry, dict):
                label = str(entry.get("display_name") or "").strip()
            elif isinstance(entry, str):
                label = entry.strip()
            if not label and tid:
                label = tid.split("/")[-1].replace("_", " ").strip().title()
            if label:
                blessings_out.append({"name": label, "tier": tier})

    return perks_out, blessings_out



def decode(store_label,sdata,names):
    loc_dict,master_items={},{}
    gems,weapon_ids=[],set()
    rot_end = sdata.get("currentRotationEnd")
    if rot_end is not None:
        try:
            expiry = float(rot_end)
            if expiry > 1e11:
                expiry /= 1000
            if expiry <= time.time():
                raise ValueError("Expired store rotation")
        except (TypeError, OverflowError):
            raise ValueError("Invalid store rotation")
    offers = sdata.get("personal")
    if not isinstance(offers, list):
        raise ValueError("Missing offers")
    for offer in offers:
        if offer.get("state") == "completed":
            continue
        desc = offer.get("description") or {}
        ov = desc.get("overrides") or {}
        item_id = desc.get("id") or ""
        price_obj = (offer.get("price") or {}).get("amount") or {}
        price_val = price_obj.get("amount")
        currency = price_obj.get("type")
        if item_id.startswith("content/items/weapons/player/"):
            weapon_ids.add(item_id)
        disp_name = names.get(item_id) or _pretty_item_name(item_id, master_items, loc_dict)

        if desc.get("type") == "gadget":
            if item_id not in names and re.fullmatch(r"defensive_gadget_\d+", item_id.rsplit("/", 1)[-1]):
                disp_name = "Curio"
            base_lvl = int(ov.get("baseItemLevel") or ov.get("itemLevel") or 0)
            ms = _extract_curio_main_stat(ov)
            c_perks, _ = _extract_perks_and_blessings(ov, loc_dict, is_curio=True)
            gems.append({
                "store": store_label,
                "type": "CURIO",
                "item_id": item_id,
                "name": disp_name,
                "power": base_lvl,
                "main_stat": ms,
                "rarity": int(ov.get("rarity") or 0),
                "perks": c_perks,
                "blessings": [],
                "price": price_val,
                "currency": currency,
            })
        else:
            max_stats = _preview_max_stats(
                ov.get("base_stats") or [],
                loc_dict,
                ov.get("expertise_stat_increases"),
            )
            # Confirmed against the in-game inventory for this specific Mk.
            if item_id == "content/items/weapons/player/ranged/crossbow_p1_m1":
                for stat in max_stats:
                    if stat["name"] == "Crowd Control":
                        stat["name"] = "Collateral"
            # The same internal "cleave" label denotes efficiency on these families.
            if item_id.rsplit("/",1)[-1].startswith(("transonic_sword_transonic_knife_", "combatsword_p4_", "combatsword_shield_")):
                for stat in max_stats:
                    if stat["name"] == "Cleave Damage":
                        stat["name"] = "Cleave Efficiency"
            if len(max_stats) == 5:
                c80 = sum(1 for x in max_stats if x["max"] == 80)
                cdump = sum(1 for x in max_stats if 60 <= x["max"] <= 62)
                god_roll = c80 == 4 and cdump == 1
                dump_item = min(max_stats, key=lambda x: x["max"])
                w_perks, w_blessings = _extract_perks_and_blessings(ov, loc_dict, is_curio=False)
                gems.append({
                    "store": store_label,
                    "type": "GOD_ROLL" if god_roll else "WEAPON",
                    "item_id": item_id,
                    "weapon_type": (master_items.get(item_id) or {}).get("item_type", "") or (
                        "WEAPON_MELEE" if item_id.startswith("content/items/weapons/player/melee/") else
                        "WEAPON_RANGED" if item_id.startswith("content/items/weapons/player/ranged/") else ""
                    ),
                    "name": disp_name,
                    "dump_stat": dump_item["name"],
                    "dump_val": dump_item["max"],
                    "total_potential": sum(x["max"] for x in max_stats),
                    "stats": max_stats,
                    "perks": w_perks,
                    "blessings": w_blessings,
                    "base_level": int(ov.get("baseItemLevel") or 0),
                    "rarity": int(ov.get("rarity") or 0),
                    "price": price_val,
                    "currency": currency,
                })

    now=datetime.now()
    return dict(scanned_at=now.strftime("%Y-%m-%d %H:%M:%S"),scanned_hour=now.strftime("%Y-%m-%d %H"),
                rotation_end=rot_end,gems=gems,weapon_ids=sorted(weapon_ids))
