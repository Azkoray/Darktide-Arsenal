local mod = get_mod("AccountTracker")

return {
	name = mod:localize("mod_name"),
	description = mod:localize("mod_description"),
	is_togglable = true,
	options = {
		widgets = {
			{
				setting_id = "show_notifications",
				type = "checkbox",
				default_value = true,
			},

		},
	},
}
