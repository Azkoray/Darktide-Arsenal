return {
	run = function()
		fassert(rawget(_G, "new_mod"), "`AccountTracker` encountered an error loading the Darktide Mod Framework.")

		new_mod("AccountTracker", {
			mod_script       = "AccountTracker/scripts/mods/AccountTracker/AccountTracker",
			mod_data         = "AccountTracker/scripts/mods/AccountTracker/AccountTracker_data",
			mod_localization = "AccountTracker/scripts/mods/AccountTracker/AccountTracker_localization",
		})
	end,
	packages = {},
}
