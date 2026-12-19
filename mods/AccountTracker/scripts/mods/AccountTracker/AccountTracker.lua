local mod = get_mod("AccountTracker")
if not mod then return end

local DMF = get_mod("DMF")
local _io = DMF and Mods and Mods.lua and Mods.lua.io and DMF.deepcopy(Mods.lua.io) or nil
local _os = DMF and Mods and Mods.lua and Mods.lua.os and DMF.deepcopy(Mods.lua.os) or nil

local Items = require("scripts/utilities/items")
local WeaponStats = require("scripts/utilities/weapon_stats")
local MasterItems = require("scripts/backend/master_items")
local _ok_sn, StoreNames = pcall(require, "scripts/settings/backend/store_names")
if not _ok_sn then StoreNames = nil end

-- The installer can pin the folder when DMF doesn't expose getenv.
local data_folder = nil
if not data_folder and _os and _os.getenv then
    local ok, appdata = pcall(_os.getenv, "APPDATA")
    if ok and appdata then data_folder = appdata .. "/Fatshark/Darktide" end
end
if not data_folder then
    mod:error("AccountTracker: missing data folder")
    return
end
local SNAPSHOT_PATH = data_folder .. "/account_snapshot.json"
local SNAPSHOT_TMP = SNAPSHOT_PATH .. ".tmp"
local SNAPSHOT_BAK = SNAPSHOT_PATH .. ".bak"
local STATUS_PATH = data_folder .. "/account_tracker_status.json"

-- ============================================================================
-- SAFE JSON ENCODER / DECODER (Uses engine cjson when available + safe fallback)
-- ============================================================================

local function _escape_str(s)
	return tostring(s)
		:gsub("\\", "\\\\")
		:gsub('"', '\\"')
		:gsub("\n", "\\n")
		:gsub("\r", "\\r")
		:gsub("\t", "\\t")
		:gsub("[%z\1-\31]", "")
end

local function _is_array(t)
	local count = 0
	for k, _ in pairs(t) do
		if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
			return false
		end
		count = count + 1
	end
	for i = 1, count do
		if t[i] == nil then return false end
	end
	return count > 0
end

local function _encode_value(val, depth)
	depth = depth or 0
	if depth > 12 then return "null" end
	local t = type(val)
	if t == "nil" then
		return "null"
	elseif t == "boolean" then
		return val and "true" or "false"
	elseif t == "number" then
		if val ~= val or val == math.huge or val == -math.huge then
			return "0"
		end
		if math.floor(val) == val then
			return string.format("%.0f", val)
		end
		return tostring(val)
	elseif t == "string" then
		return '"' .. _escape_str(val) .. '"'
	elseif t == "table" then
		local parts = {}
		if _is_array(val) then
			for i = 1, #val do
				parts[i] = _encode_value(val[i], depth + 1)
			end
			return "[" .. table.concat(parts, ",") .. "]"
		else
			local keys = {}
			for k, _ in pairs(val) do
				if type(k) == "string" or type(k) == "number" then
					keys[#keys + 1] = k
				end
			end
			table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
			for i = 1, #keys do
				local k = keys[i]
				local encoded = _encode_value(val[k], depth + 1)
				parts[#parts + 1] = '"' .. _escape_str(tostring(k)) .. '":' .. encoded
			end
			return "{" .. table.concat(parts, ",") .. "}"
		end
	end
	return "null"
end

local function _json_encode(tbl)
	if rawget(_G, "cjson") and type(cjson.encode) == "function" then
		local ok, res = pcall(cjson.encode, tbl)
		if ok and type(res) == "string" then
			return res
		end
	end
	return _encode_value(tbl, 0)
end

local function _json_decode(str)
	if type(str) ~= "string" or str == "" then return nil end
	if rawget(_G, "cjson") and type(cjson.decode) == "function" then
		local ok, res = pcall(cjson.decode, str)
		if ok and type(res) == "table" then
			return res
		end
	end
	return nil
end

local function _now_str()
	if _os and _os.date then
		return _os.date("%Y-%m-%d %H:%M:%S")
	end
	return ""
end

local function _hour_key()
	if _os and _os.date then
		return _os.date("%Y-%m-%d %H")
	end
	return ""
end

local function _strip_markup(s)
	if type(s) ~= "string" then return "" end
	local clean = s:gsub("{#[^}]*}", "")
	clean = clean:gsub("★+%s*", "")
	clean = clean:gsub("^%s+", ""):gsub("%s+$", "")
	return clean
end

local function _safe_localize(key)
	if type(key) ~= "string" or key == "" then return "" end
	local ok, val = pcall(Localize, key)
	if ok and type(val) == "string" then
		return _strip_markup(val)
	end
	return key
end

-- ============================================================================
-- PERSISTENT SNAPSHOT STATE (READ + MERGE + WRITE)
-- ============================================================================

local function _default_snapshot()
	return {
		schema_version = 1,
		updated_at = _now_str(),
		wallets = {},
		characters = {},
		store_highlights = {},
	}
end

local _snapshot = nil

local function _try_read_snapshot_file(path)
	if not _io or not _io.open then return nil end
	local f = _io.open(path, "r")
	if not f then return nil end
	local content = f:read("*a")
	f:close()
	local parsed = _json_decode(content)
	if type(parsed) == "table" then
		parsed.wallets = type(parsed.wallets) == "table" and parsed.wallets or {}
		parsed.characters = type(parsed.characters) == "table" and parsed.characters or {}
		parsed.store_highlights = type(parsed.store_highlights) == "table" and parsed.store_highlights or {}
		return parsed
	end
	return nil
end

local function _load_snapshot()
	if _snapshot then return _snapshot end
	local parsed = _try_read_snapshot_file(SNAPSHOT_PATH) or _try_read_snapshot_file(SNAPSHOT_BAK)
	if parsed then
		_snapshot = parsed
		return _snapshot
	end
	_snapshot = _default_snapshot()
	return _snapshot
end

local _catalog_captured = false
local function _capture_item_catalog(snap)
	if _catalog_captured or type(MasterItems.get_cached) ~= "function" then return end
	local ok, cache = pcall(MasterItems.get_cached)
	if not ok or type(cache) ~= "table" then return end
	local names, count = {}, 0
	for id, item in pairs(cache) do
		if type(id) == "string" and type(item) == "table" and
			(id:find("content/items/weapons/player/melee/", 1, true) == 1 or id:find("content/items/weapons/player/ranged/", 1, true) == 1 or id:find("content/items/gadgets/", 1, true) == 1) and
			(item.item_type == "WEAPON_MELEE" or item.item_type == "WEAPON_RANGED" or item.item_type == "GADGET") then
			local tail = id:match("([^/]+)$") or ""
			if not tail:match("^bot_") and not tail:match("^test_") then
				local named, name = pcall(Items.display_name, item)
				if named and type(name) == "string" then
					name = _strip_markup(name)
					local lower = name:lower()
					if name ~= "" and name ~= "-" and not lower:find("n/a", 1, true) and not lower:find("loc_", 1, true) and not lower:find("<unlocalized", 1, true) then
						names[id] = name
						count = count + 1
					end
				end
			end
		end
	end
	if count > 0 then snap.item_names = names; _catalog_captured = true end
end

local function _save_snapshot()
	if not _io or not _io.open then return false end
	local snap = _load_snapshot()
	pcall(_capture_item_catalog, snap)
	snap.updated_at = _now_str()
	local ok_enc, json_str = pcall(_json_encode, snap)
	if not ok_enc or type(json_str) ~= "string" or json_str == "" then return false end

	-- Atomic write via .tmp + .bak so power loss / Alt+F4 never corrupts the snapshot
	local wrote_atomic = false
	if _os and _os.rename then
		local tf = _io.open(SNAPSHOT_TMP, "w+")
		if tf then
			tf:write(json_str)
			pcall(tf.flush, tf)
			tf:close()
			if _os.remove then
				pcall(_os.remove, SNAPSHOT_BAK)
			end
			pcall(_os.rename, SNAPSHOT_PATH, SNAPSHOT_BAK)
			local ok_ren = _os.rename(SNAPSHOT_TMP, SNAPSHOT_PATH)
			if ok_ren then
				wrote_atomic = true
			end
		end
	end

	if not wrote_atomic then
		local f = _io.open(SNAPSHOT_PATH, "w+")
		if not f then return false end
		f:write(json_str)
		pcall(f.flush, f)
		f:close()
	end

	return true
end

-- ============================================================================
-- ITEM EXTRACTOR (WEAPONS + CURIOS)
-- ============================================================================

local function _extract_perks(perks)
	local out = {}
	if type(perks) ~= "table" then return out end
	for i = 1, #perks do
		local p = perks[i]
		if p and p.id then
			local desc = p.id
			local ok_item, perk_item = pcall(MasterItems.get_item, p.id)
			if ok_item and perk_item and Items.trait_description then
				local ok_d, d = pcall(Items.trait_description, perk_item, p.rarity, p.value or 0)
				if ok_d and type(d) == "string" and d ~= "" then
					desc = _strip_markup(d)
				end
			end
			out[#out + 1] = {
				id = p.id,
				rarity = p.rarity or 0,
				text = desc,
			}
		end
	end
	return out
end

local function _extract_blessings(traits)
	local out = {}
	if type(traits) ~= "table" then return out end
	for i = 1, #traits do
		local t = traits[i]
		if t and t.id then
			local name = t.id
			local desc = ""
			local ok_item, trait_item = pcall(MasterItems.get_item, t.id)
			if ok_item and trait_item then
				if trait_item.display_name then
					name = _safe_localize(trait_item.display_name)
				end
				if Items.trait_description then
					local ok_d, d = pcall(Items.trait_description, trait_item, t.rarity, t.value)
					if ok_d and type(d) == "string" then
						desc = _strip_markup(d)
					end
				end
			end
			out[#out + 1] = {
				id = t.id,
				rarity = t.rarity or 0,
				name = name,
				text = desc,
			}
		end
	end
	return out
end

local function _extract_item(item)
	if type(item) ~= "table" then return nil end
	local item_type = item.item_type
	if item_type ~= "WEAPON_MELEE" and item_type ~= "WEAPON_RANGED" and item_type ~= "GADGET" then
		return nil
	end

	local gear_id = item.gear_id or item.uuid or ""
	local name = ""
	if Items.display_name then
		local ok_n, n = pcall(Items.display_name, item)
		if ok_n and type(n) == "string" then
			name = _strip_markup(n)
		end
	end
	if name == "" and item.display_name then
		name = _safe_localize(item.display_name)
	end

	local family = ""
	if item.__master_item and item.__master_item.parent_pattern then
		family = tostring(item.__master_item.parent_pattern)
	elseif item.parent_pattern then
		family = tostring(item.parent_pattern)
	end

	local favorited = false
	if gear_id ~= "" and Items.is_item_id_favorited then
		local ok_f, fav = pcall(Items.is_item_id_favorited, gear_id)
		if ok_f and fav then favorited = true end
	end

	if item_type == "GADGET" then
		local power = item.baseItemLevel or (item.__master_item and item.__master_item.baseItemLevel) or item.itemLevel or 0
		local blessings = _extract_blessings(item.traits)
		local main_stat = blessings[1] and blessings[1].text or ""
		return {
			gear_id = gear_id,
			item_type = "GADGET",
			name = name,
			rarity = item.rarity or 0,
			power = tonumber(power) or 0,
			favorited = favorited,
			main_stat = main_stat,
			perks = _extract_perks(item.perks),
		}
	end

	-- WEAPON_MELEE or WEAPON_RANGED
	local empower = 0
	local expertise_known = false
	if Items.expertise_level then
		local ok_e, e = pcall(Items.expertise_level, item, true)
		if ok_e and tonumber(e) then
			expertise_known = true
			empower = math.floor(tonumber(e) + 0.5)
		end
	end

	local stats = {}
	local max_vals = {}
	local min_stat_name = ""
	local min_stat_val = 999
	local total_potential = 0

	local ok_ws, ws = pcall(WeaponStats.new, WeaponStats, item)
	if ok_ws and ws and ws.get_comparing_stats then
		local ok_cs, comparing_stats = pcall(ws.get_comparing_stats, ws)
		if ok_cs and type(comparing_stats) == "table" then
			local cloned = table.clone(comparing_stats)
			local max_exp = Items.max_expertise_level and Items.max_expertise_level() or 500
			local delta_exp = math.max(0, max_exp - empower)
			local ok_ms, max_stats = pcall(Items.preview_stats_change, item, delta_exp, cloned)

			for i = 1, #cloned do
				local st = cloned[i]
				if st and st.display_name then
					local stat_label = _safe_localize(st.display_name)
					local cur_pct = math.floor(((st.fraction or 0) * 100) + 0.5)
					local max_pct = cur_pct
					if ok_ms and type(max_stats) == "table" and max_stats[st.display_name] then
						local ms = max_stats[st.display_name]
						if ms.fraction then
							max_pct = math.floor((ms.fraction * 100) + 0.5)
						elseif ms.value then
							max_pct = math.floor(tonumber(ms.value) + 0.5)
						end
					end
					stats[#stats + 1] = {
						name = stat_label,
						current = cur_pct,
						max = max_pct,
					}
					max_vals[#max_vals + 1] = max_pct
					total_potential = total_potential + max_pct
					if max_pct < min_stat_val then
						min_stat_val = max_pct
						min_stat_name = stat_label
					end
				end
			end
		end
	end

	local count_80 = 0
	local count_dump = 0
	for i = 1, #max_vals do
		if max_vals[i] == 80 then
			count_80 = count_80 + 1
		elseif max_vals[i] >= 60 and max_vals[i] <= 62 then
			count_dump = count_dump + 1
		end
	end
	local is_god_roll = (#max_vals == 5 and count_80 == 4 and count_dump == 1)

	return {
		gear_id = gear_id,
		item_type = item_type,
		name = name,
		family = family,
		rarity = item.rarity or 0,
		empower = expertise_known and empower or nil,
		is_starter = expertise_known and empower == 0,
		item_id = (item.__master_item and item.__master_item.name) or item.name,
		favorited = favorited,
		total_potential = total_potential,
		god_roll = is_god_roll,
		dump_stat = min_stat_name,
		dump_val = min_stat_val < 999 and min_stat_val or 0,
		stats = stats,
		perks = _extract_perks(item.perks),
		blessings = _extract_blessings(item.traits),
	}
end

-- ============================================================================
-- CHARACTER, WALLET, CONTRACTS, PRESETS, INVENTORY & MASTERY CAPTURE
-- ============================================================================

local function _ensure_char(snap, char_id)
	snap.characters[char_id] = snap.characters[char_id] or {
		character_id = char_id,
	}
	return snap.characters[char_id]
end

local function _capture_profile(profile)
	if type(profile) ~= "table" or not profile.character_id then return nil end
	local snap = _load_snapshot()
	local char_id = tostring(profile.character_id)
	local c = _ensure_char(snap, char_id)

	c.name = tostring(profile.name or c.name or "")
	c.archetype = profile.archetype and tostring(profile.archetype.name or "") or (c.archetype or "")
	c.level = tonumber(profile.current_level) or c.level or 0
	c.updated_at = _now_str()

	-- True level if mod is loaded
	local tl_mod = get_mod("true_level")
	if tl_mod and tl_mod.get_true_levels then
		local ok_tl, tl = pcall(tl_mod.get_true_levels, char_id)
		if ok_tl and type(tl) == "table" and tl.true_level then
			c.true_level = tl.true_level
		end
	end

	return c
end

-- The account wallet is shared. Legacy character wallets can contain shadow zeros.
local _bg_clock = 0
local wallet_request = 0
local wallet_at = -100
local inventory_at, inventory_seq = {}, {}
local function _capture_wallets(force)
    if not force and _bg_clock - wallet_at < 3 then return end
    local store = Managers and Managers.data_service and Managers.data_service.store
    if not store or not store.account_wallets then return end
    local ok, promise = pcall(store.account_wallets, store)
    if not ok or not promise or not promise.next then return end
    wallet_request = wallet_request + 1
    wallet_at = _bg_clock
    local serial = wallet_request
    promise:next(function(data)
        if serial ~= wallet_request or type(data) ~= "table" then return end
        local amounts = {}
        for _, key in ipairs({"credits","plasteel","diamantine","marks"}) do
            local amount
            for _, wallet in ipairs(data.wallets or {}) do
                local b = wallet and wallet.balance
                if b and b.type == key then
                    local v = tonumber(b.amount)
                    if not v or v < 0 or v % 1 ~= 0 or (amount and amount ~= v) then return end
                    amount = v
                end
            end
            if amount == nil and type(data.by_type) == "function" then
                local success, wallet = pcall(data.by_type, data, key)
                if success and wallet and wallet.balance then amount = tonumber(wallet.balance.amount) end
            end
            if not amount or amount < 0 or amount % 1 ~= 0 then return end
            amounts[key] = amount
        end
        local snap = _load_snapshot()
        snap.wallets = amounts
        snap.wallet_source = "account"
        snap.wallet_updated_at = _now_str()
        _save_snapshot()
    end):catch(function() end)
end

local function _capture_inventory_for_char(char_id, char_name, on_result, is_current, force)
    char_id = tostring(char_id)
    -- Coalesce view events. Never turn a skipped request into a completed batch.
    if not on_result and not force and _bg_clock - (inventory_at[char_id] or -100) < 2 then return end
	local function done(ok)
		if on_result then pcall(on_result, ok) end
	end
	local gear_svc = Managers and Managers.data_service and Managers.data_service.gear
	if not gear_svc or not gear_svc.fetch_inventory then done(false); return end

	local ok, promise = pcall(gear_svc.fetch_inventory, gear_svc, char_id)
	if not ok or not promise or not promise.next then done(false); return end

	local seq = (inventory_seq[char_id] or 0) + 1
    inventory_seq[char_id], inventory_at[char_id] = seq, _bg_clock
    promise:next(function(items_by_id)
        if inventory_seq[char_id] ~= seq then done(false); return end
		if is_current and not is_current() then return end
		if type(items_by_id) ~= "table" then done(false); return end
		local snap = _load_snapshot()
		local c = _ensure_char(snap, tostring(char_id))

		local weapons = {}
		local curios = {}
		local junk_count = 0

		for _, item in pairs(items_by_id) do
			local parsed = _extract_item(item)
			if parsed then
				if parsed.item_type == "GADGET" then
					curios[#curios + 1] = parsed
				else
					weapons[#weapons + 1] = parsed
					if not parsed.is_starter and not parsed.favorited and not parsed.god_roll and (parsed.empower or 0) < 480 then
						junk_count = junk_count + 1
					end
				end
			end
		end

		table.sort(weapons, function(a, b)
			if a.favorited ~= b.favorited then return a.favorited end
			if a.empower ~= b.empower then return a.empower > b.empower end
			return a.name < b.name
		end)
		table.sort(curios, function(a, b)
			if a.power ~= b.power then return a.power > b.power end
			return a.main_stat < b.main_stat
		end)

		c.inventory_weapons = weapons
		c.inventory_curios = curios
		c.non_fav_non_godroll_count = junk_count
		c.inventory_updated_at = _now_str()

		local saved = _save_snapshot()
		done(saved == true)
	end):catch(function() done(false) end)
end

local function _capture_current_player_full(optional_view, force)
	local player = (optional_view and optional_view._preview_player)
		or (Managers and Managers.player and Managers.player:local_player_safe(1))
	if not player then return end
	local profile = player.profile and player:profile() or nil
	if not profile or not profile.character_id then return end

	local char_id = tostring(profile.character_id)
	local c = _capture_profile(profile)
	_capture_wallets(force)
	_capture_inventory_for_char(char_id, c and c.name or "", nil, nil, force)
	_save_snapshot()
end

-- ============================================================================
-- BACKGROUND SYNC QUEUE (ALL OPERATIVES: INVENTORIES + HOURLY STORES)
-- ============================================================================

local _bg_queue = {}
local _bg_queued_keys = {}
local _bg_timer = 0
local _bg_hourly_check_timer = 0
local _bg_batch_inv = 0
local _bg_batch_stores = 0
local _bg_batch_failed = 0
local _bg_pending = {}

local _purchase_refresh = nil
local _session_inv_synced = {}
local _sync_announced = false
local sync_messages = {
    en="Sync complete", tr="Senkronizasyon tamamlandı", de="Synchronisierung abgeschlossen",
    fr="Synchronisation terminée", es="Sincronización completada", it="Sincronizzazione completata",
    ["pt-BR"]="Sincronização concluída", pl="Synchronizacja zakończona", ru="Синхронизация завершена",
    zh="同步完成", ja="同期が完了しました", ko="동기화 완료"
}
local function _sync_message()
    local ok, code = pcall(function()
        local f = _io.open(data_folder .. "/arsenal_language.json","r")
        if not f then return end
        local value = f:read(32)
        f:close()
        return (value or ""):match('^%s*"([a-zA-Z%-]+)"%s*$')
    end)
    return "Darktide Arsenal\n" .. (ok and sync_messages[code] or sync_messages.en)
end
local function _announce_sync()
    if _sync_announced or not next(_session_inv_synced) then return end
    local roster = _load_snapshot().roster
    for _, id in ipairs((roster and roster.ids) or {}) do
        if not _session_inv_synced[tostring(id)] then return end
    end
    _sync_announced = true
    if mod:get("show_notifications") ~= false then
        pcall(mod.notify, mod, "%s", _sync_message())
    end
end
local _status_timer = 30

local function _write_mod_status(active)
	if not _io or not _io.open then return end
	local f = _io.open(STATUS_PATH, "w+")
	if not f then return end
	f:write('{"arsenal":true,"active":' .. (active and "true" or "false") .. ',"updated_at":"' .. _now_str() .. '"}')
	pcall(f.flush, f)
	f:close()
end

local function _extract_store_gems(offers, store_label)
	local gems = {}
	if type(offers) ~= "table" then return gems end
	for i = 1, #offers do
		local offer = offers[i]
		local item = offer and offer.item
		if not item and offer and offer.description and offer.description.id and MasterItems.get_store_item_instance then
			local ok_i, inst = pcall(MasterItems.get_store_item_instance, offer.description)
			if ok_i then item = inst end
		end
		local parsed = _extract_item(item)
		local price_amount = offer and offer.price and offer.price.amount and tonumber(offer.price.amount.amount) or nil
		local price_type = offer and offer.price and offer.price.amount and offer.price.amount.type and tostring(offer.price.amount.type) or nil
		if parsed and offer.state ~= "completed" then
			if parsed.item_type == "GADGET" then
				gems[#gems + 1] = {
					store = store_label,
					type = "CURIO",
					item_id = offer.description and offer.description.id or nil,
					name = parsed.name,
					power = parsed.power,
					perks = parsed.perks, rarity = parsed.rarity,
					main_stat = parsed.main_stat,
					price = price_amount,
					currency = price_type,
				}
			else
				gems[#gems + 1] = {
					store = store_label,
					type = parsed.god_roll and "GOD_ROLL" or "WEAPON",
					item_id = (offer.description and offer.description.id) or parsed.item_id,
					weapon_type = parsed.item_type,
					stats = parsed.stats,
					perks = parsed.perks,
					blessings = parsed.blessings,
					rarity = parsed.rarity,
					name = parsed.name,
					dump_stat = parsed.dump_stat,
					dump_val = parsed.dump_val,
					total_potential = parsed.total_potential,
					price = price_amount,
					currency = price_type,
				}
			end
		end
	end
	return gems
end

local function _record_store_result(char_id, char_name, archetype, store_label, gems, rotation_end, offers)
	local snap = _load_snapshot()
	local now_str = _now_str()
	local hour_key = _hour_key()
	local expires = tonumber(rotation_end)
    if expires and expires > 1e11 then expires = expires / 1000 end
    if expires and _os and _os.time and expires <= _os.time() then return false end
    local ids = {}
    for _, offer in pairs(offers or {}) do
        local key = type(offer) == "table" and offer.description and offer.description.id
        if type(key) == "string" and key:find("content/items/weapons/player/", 1, true) == 1 then ids[#ids+1]=key end
    end
    local store_entry = {
        weapon_ids = ids,
        full_offers = true,
		scanned_at = now_str,
		scanned_hour = hour_key,
		rotation_end = rotation_end,
		gems = gems,
	}

	if char_id and char_id ~= "" then
		local c = _ensure_char(snap, tostring(char_id))
		if char_name and char_name ~= "" then c.name = char_name end
		if archetype and archetype ~= "" then c.archetype = archetype end
		c.stores = type(c.stores) == "table" and c.stores or {}
		c.stores[store_label] = store_entry
	end

	snap.store_highlights[store_label] = {
		scanned_at = now_str,
		scanned_hour = hour_key,
		character_id = char_id,
		character_name = char_name or "",
		archetype = archetype or "",
		gems = gems,
	}
	return _save_snapshot()
end

local function _fetch_remote_store_for_char(char_id, archetype, char_name, store_label, on_result, is_current)
	local function done(ok) if on_result then pcall(on_result, ok) end end
	if not StoreNames or not StoreNames.by_archetype then done(false); return end
	if not char_id or char_id == "" or not archetype or archetype == "" then done(false); return end
	if not Managers or not Managers.backend or not Managers.backend:authenticated() then done(false); return end

	local store_svc = Managers.data_service and Managers.data_service.store
	local store_iface = (store_svc and store_svc._backend_interface and store_svc._backend_interface.store)
		or (Managers.backend.interfaces and Managers.backend.interfaces.store)
	if not store_iface then done(false); return end

	local store_map = store_label == "Armoury_Exchange" and StoreNames.by_archetype.credit or StoreNames.by_archetype.mark
	if type(store_map) ~= "table" then done(false); return end
	local fn_name = store_map[archetype]
	if not fn_name or type(store_iface[fn_name]) ~= "function" then done(false); return end

	local time_since_launch = Application and Application.time_since_launch and Application.time_since_launch() or 0
	local ok, promise = pcall(store_iface[fn_name], store_iface, time_since_launch, tostring(char_id))
	if not ok or not promise or not promise.next then done(false); return end

	promise:next(function(store_front)
		if is_current and not is_current() then return end
		local store_data = store_front and store_front.data
		if type(store_data) ~= "table" or type(store_data.personal) ~= "table" then done(false); return end
		local offers = store_data.personal
		local rotation_end = store_data and store_data.currentRotationEnd or nil
		local gems = _extract_store_gems(offers, store_label)
		done(_record_store_result(char_id, char_name, archetype, store_label, gems, rotation_end, offers) == true)
	end):catch(function()
		done(false)
	end)
end

local function _enqueue_job(key, job)
	if _bg_queued_keys[key] then return end
	_bg_queued_keys[key] = true
	_bg_queue[#_bg_queue + 1] = { key = key, job = job }
end

local function _enqueue_operative_sync(char_id, archetype, char_name, include_inventory, force_stores)
	if not char_id or char_id == "" then return end
	char_id = tostring(char_id)
	local snap = _load_snapshot()
	local c = snap.characters[char_id]
	local cur_hour = _hour_key()

	if include_inventory and not _session_inv_synced[char_id] then
		_session_inv_synced[char_id] = true
		_enqueue_job("inv:" .. char_id, {
			kind = "inv",
			char_id = char_id,
			char_name = char_name or (c and c.name) or "",
		})
	end

	if archetype and archetype ~= "" then
		local labels = { "Armoury_Exchange", "Sire_Melk" }
		for i = 1, #labels do
			local lbl = labels[i]
			local existing = c and type(c.stores) == "table" and c.stores[lbl]
			local expiry = existing and tonumber(existing.rotation_end)
            if expiry and expiry > 1e11 then expiry = expiry / 1000 end
            local expired = expiry and _os and _os.time and expiry <= _os.time()
            local already_this_hour = existing and existing.full_offers and not expired and existing.scanned_hour == cur_hour
			if force_stores or not already_this_hour then
				_enqueue_job("store:" .. char_id .. ":" .. lbl .. ":" .. cur_hour, {
					kind = "store",
					char_id = char_id,
					archetype = archetype,
					char_name = char_name or (c and c.name) or "",
					store_label = lbl,
				})
			end
		end
	end
end

-- Only accept a complete profile array from the character selection screen.
local function _sync_roster(profiles, from_selection)
    if type(profiles) ~= "table" or #profiles == 0 then return end
    local ids, seen = {}, {}
    for i = 1, #profiles do
        local profile = profiles[i]
        if type(profile) ~= "table" or not profile.character_id or not profile.archetype or not profile.archetype.name then return end
        local id = tostring(profile.character_id)
        if id == "" or seen[id] then return end
        ids[i], seen[id] = id, true
    end
    local snap = _load_snapshot()
    local roster = snap.roster or {}
    local old = roster.ids or {}
    local overlap, same_members = false, #old == #ids
    for _, id in ipairs(old) do
        local present = seen[tostring(id)] == true
        overlap = overlap or present
        same_members = same_members and present
    end
    if from_selection and same_members then
        local previous = roster.selection_order or {}
        for i, id in ipairs(ids) do
            if #previous ~= #ids or previous[i] ~= id then
                roster.selection_order = ids
                _save_snapshot()
                break
            end
        end
        return
    end
    if #old > 0 and not overlap then
        wallet_request = wallet_request + 1
        wallet_at = -100
        snap.wallets, snap.wallet_source, snap.wallet_updated_at = {}, nil, nil
        snap.store_highlights = {}
    end
    for i, id in ipairs(ids) do
        local c = _ensure_char(snap, id)
        c.archetype = tostring(profiles[i].archetype.name)
        c.name = tostring(profiles[i].name or c.name or "")
        c.level = tonumber(profiles[i].current_level) or c.level or 0
    end
    snap.roster = {
        ids=ids,
        updated_at=_now_str(),
        selection_order=from_selection and ids or (same_members and roster.selection_order or nil),
    }
    _save_snapshot()
end

-- The character grid also rebuilds after a player moves an operative.
mod:hook_safe(CLASS.MainMenuView, "_sync_character_slots", function(self)
    pcall(function() _sync_roster(self:character_profiles(), true) end)
end)

if CLASS.StateMainMenu and type(CLASS.StateMainMenu._set_profiles) == "function" then
    mod:hook_safe(CLASS.StateMainMenu, "_set_profiles", function(_, profiles)
        pcall(_sync_roster, profiles)
        pcall(_capture_wallets)
    end)
end

local function _enqueue_all_known_operatives(include_inventory, force_stores)
	local snap = _load_snapshot()
	local active = {}
    for _, id in ipairs((snap.roster and snap.roster.ids) or {}) do active[tostring(id)] = true end
    for char_id, c in pairs(snap.characters) do
		if (not next(active) or active[char_id]) and type(c) == "table" and c.archetype and c.archetype ~= "" then
			_enqueue_operative_sync(char_id, c.archetype, c.name, include_inventory, force_stores)
		end
	end
end

local function _is_in_hub_or_menu()
	local game_mode_mgr = Managers and Managers.state and Managers.state.game_mode
	if not game_mode_mgr then return true end
	local ok, mode_name = pcall(game_mode_mgr.game_mode_name, game_mode_mgr)
	if not ok or not mode_name then return true end
	return mode_name == "hub" or mode_name == "prologue_hub"
end

-- ============================================================================
-- HOOK 1: CHARACTER SELECT SCREEN (CAPTURES ALL OPERATIVES + INV + STORES)
-- ============================================================================

mod:hook_safe(CLASS.MainMenuView, "_set_player_profile_information", function(self, profile, widget)
	pcall(function()
		local c = _capture_profile(profile)
		if c and c.character_id then
			_enqueue_operative_sync(c.character_id, c.archetype, c.name, true, false)
		end
		_capture_wallets()
		_save_snapshot()
	end)
end)

-- ============================================================================
-- HOOK 2: INVENTORY / LOADOUT / HADRON CRAFTING SCREEN
-- ============================================================================

mod:hook_safe(CLASS.InventoryBackgroundView, "on_enter", function(self)
	pcall(_capture_current_player_full, self)
end)

mod:hook_safe(CLASS.InventoryBackgroundView, "on_exit", function(self)
	pcall(_capture_current_player_full, self, true)
end)

mod:hook_require("scripts/ui/views/crafting_view/crafting_view", function(view_class)
	if type(view_class) ~= "table" or view_class._at_craft_hooked then return end
	view_class._at_craft_hooked = true
	if type(view_class.on_exit) == "function" then
		mod:hook_safe(view_class, "on_exit", function(self)
			pcall(_capture_current_player_full, nil, true)
		end)
	end
end)

-- ============================================================================
-- HOOK 4: STORE SCANNER (HOURLY SHOP & SIRE MELK GOD ROLL / CURIO ALERTS)
-- ============================================================================

local function _scan_store_offers(view, store_label)
	if not view then return end
	local offers = view._offers or (view._store_data and view._store_data.offers)
	if type(offers) ~= "table" or #offers == 0 then return end

	local gems = _extract_store_gems(offers, store_label)

	local player = Managers and Managers.player and Managers.player:local_player_safe(1)
	local profile = player and player.profile and player:profile() or nil
	local char_id = profile and profile.character_id and tostring(profile.character_id) or nil
	local char_name = profile and profile.name and tostring(profile.name) or ""
	local archetype = (profile and profile.archetype and tostring(profile.archetype.name or "")) or ""
	local rotation_end = view._store_data and view._store_data.current_rotation_end or nil

	_record_store_result(char_id, char_name, archetype, store_label, gems, rotation_end, offers)

end

local function _hook_vendor_view(module_path, store_label)
	mod:hook_require(module_path, function(view_class)
		if type(view_class) ~= "table" or view_class._at_hooked_v2 then return end
		view_class._at_hooked_v2 = true
		if type(view_class._on_purchase_complete) == "function" and not view_class._at_purchase_hooked then
			view_class._at_purchase_hooked = true
			mod:hook_safe(view_class, "_on_purchase_complete", function()
				-- Several checks cover backend propagation without requiring the player to wait a minute.
				_purchase_refresh = { next_at = _bg_clock + 1, attempts = 0 }
			end)
		end
		local candidates = { "_convert_offers_to_layout_entries", "_present_layout_by_slot_filter", "_update_offers", "on_exit" }
		for i = 1, #candidates do
			local method_name = candidates[i]
			if type(view_class[method_name]) == "function" then
				mod:hook_safe(view_class, method_name, function(self)
					pcall(_scan_store_offers, self, store_label)
				end)
				break
			end
		end
	end)
end

_hook_vendor_view("scripts/ui/views/credits_vendor_view/credits_vendor_view", "Armoury_Exchange")
_hook_vendor_view("scripts/ui/views/marks_vendor_view/marks_vendor_view", "Sire_Melk")
_hook_vendor_view("scripts/ui/views/credits_goods_vendor_view/credits_goods_vendor_view", "Armoury_Exchange")

function mod.on_game_state_changed(status, state_name)
	if status == "enter" and (state_name == "StateGameplay" or state_name == "StateMainMenu") then
		pcall(function()
			if _is_in_hub_or_menu() then
				_capture_wallets()
				_enqueue_all_known_operatives(false, false)
			end
		end)
	elseif status == "exit" and state_name == "StateGameplay" then
		pcall(_save_snapshot)
	end
end

function mod.update(dt)
	dt = type(dt) == "number" and dt or 0
	_bg_clock = _bg_clock + math.max(0, dt)
	for key, pending in pairs(_bg_pending) do
		if _bg_clock >= pending.deadline then pending.finish(false) end
	end
	if _purchase_refresh and _bg_clock >= _purchase_refresh.next_at then
        if _purchase_refresh.attempts ~= 1 then pcall(_capture_wallets, true) end
		local player = Managers and Managers.player and Managers.player:local_player_safe(1)
		local profile = player and player.profile and player:profile() or nil
		if profile and profile.character_id then
			_enqueue_job("purchase:" .. tostring(profile.character_id), { kind = "purchase", char_id = tostring(profile.character_id), char_name = profile.name or "" })
		end
		_purchase_refresh.attempts = _purchase_refresh.attempts + 1
		if _purchase_refresh.attempts >= 3 then _purchase_refresh = nil
		else _purchase_refresh.next_at = _bg_clock + 3 end
	end
	_status_timer = _status_timer + dt
	if _status_timer >= 30 then
		_status_timer = 0
		pcall(_write_mod_status, true)
	end

	-- Process 1 queued background job every 0.45s (zero lag, zero server spam)
	if #_bg_queue > 0 then
		_bg_timer = _bg_timer + dt
		if _bg_timer >= 0.45 then
			_bg_timer = 0
			local item = table.remove(_bg_queue, 1)
			if item and item.job then
				local job = item.job
				local pending = { deadline = _bg_clock + 20 }
				_bg_pending[item.key] = pending
				local function current() return _bg_pending[item.key] == pending end
				pending.finish = function(success)
					if not current() then return end
					_bg_pending[item.key] = nil
					_bg_queued_keys[item.key] = nil
					if job.kind == "inv" and not success then _session_inv_synced[job.char_id] = nil end
					if job.kind ~= "purchase" then
						if not success then _bg_batch_failed = _bg_batch_failed + 1
						elseif job.kind == "inv" then _bg_batch_inv = _bg_batch_inv + 1
						else _bg_batch_stores = _bg_batch_stores + 1 end
					end
				end
				local ok
				if job.kind == "inv" or job.kind == "purchase" then
					ok = pcall(_capture_inventory_for_char, job.char_id, job.char_name, pending.finish, current)
				else
					ok = pcall(_fetch_remote_store_for_char, job.char_id, job.archetype, job.char_name, job.store_label, pending.finish, current)
				end
				if not ok then pending.finish(false) end
			end
		end
	end
	if #_bg_queue == 0 and next(_bg_pending) == nil and (_bg_batch_inv > 0 or _bg_batch_stores > 0 or _bg_batch_failed > 0) then
		if _bg_batch_failed == 0 then _announce_sync() end
		_bg_batch_inv, _bg_batch_stores, _bg_batch_failed = 0, 0, 0
	end
	if #_bg_queue == 0 then
		-- Every 60s while safely in Hub/Menu, check if top-of-hour store reset passed
		_bg_hourly_check_timer = _bg_hourly_check_timer + dt
		if _bg_hourly_check_timer >= 60 then
			_bg_hourly_check_timer = 0
			pcall(function()
				if _is_in_hub_or_menu() then
					_enqueue_all_known_operatives(true, false)
                    _capture_wallets()
					-- Keep the active operative's inventory current after purchases.
					local player = Managers and Managers.player and Managers.player:local_player_safe(1)
					local profile = player and player.profile and player:profile() or nil
					if profile and profile.character_id and not _bg_queued_keys["inv:" .. tostring(profile.character_id)] and not _purchase_refresh then
						_capture_inventory_for_char(tostring(profile.character_id), profile.name or "")
					end
				end
			end)
		end
	end
end

function mod.on_unload(exit_game)
	pcall(_write_mod_status, false)
	pcall(_save_snapshot)
end

-- Silent fallback chat command (no keybind)
mod:command("snapshot", "Manually save AccountTracker JSON snapshot", function()
	pcall(_capture_current_player_full, nil, true)
	pcall(_enqueue_all_known_operatives, true, true)
	_save_snapshot()
end)
