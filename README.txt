DARKTIDE ARSENAL   |   Windows x64   |   v1.0.1

1. Install and enable Darktide Mod Loader and Darktide Mod Framework (DMF).
   Loader   https://www.nexusmods.com/warhammer40kdarktide/mods/19
   DMF      https://www.nexusmods.com/warhammer40kdarktide/mods/8
2. Close Darktide. Extract the ZIP and double-click Darktide Arsenal.exe.
3. Confirm the game folder and installation. If asked, select the folder
   containing binaries and mods. AccountTracker is included.
4. Start Darktide and wait for sync at character selection. The panel opens
   in your default browser. Use the ENG menu to choose one of 12 panel languages.

The first successful sync per game session shows one Darktide Arsenal
notification in the last selected panel language (default English).
The game mod status opens a sync summary. NEW compares successful scans
per character and store. A green +N counts temporary substitutes only.
Export shares the target list without personal notes. Import merges into
a draft and keeps existing targets. Review before saving.
Unknown weapon IDs are recorded locally in unknown-weapons.json.
Closing the last panel tab ends the app after a short delay.

No Python installation or account sign-in required. The local page is at
http://127.0.0.1:47891/ while Arsenal runs. Leave the tab open for alerts.
By default new stock requires the game and mod. Stay at character selection or in
the hub. In missions the hourly check can wait until you return. The
open panel updates automatically. Close any open dialog to see new rows.
Recommended includes targets and temporary Curios. God Rolls shows starred
items, Curios includes lower rolls, and All clears filters and shows all
available weapon and Curio offers. Completed purchases are excluded. Saved inventory remains
on this PC. After a game update, check the loader is still enabled.
Open Game mod to check the live signal. Only a recent AccountTracker
heartbeat confirms the mod is loaded. If still missing after 90 seconds
at character selection, close the game and check Mod Loader and DMF.
Open Manage Arsenal.cmd for repair, removal, an optional desktop shortcut
or a local diagnostics file. No report is sent. A shortcut points to this
folder. Recreate it if you move the EXE. Arsenal setup messages and this guide are in English.

TIME FORMAT
Open the language menu and select 12 h or 24 h. This changes the display
format, and is saved in your browser.

NOTIFICATIONS
Use the bell in the dashboard to adjust visual alerts and sound independently.
Clicking, filtering, and selecting offers are silent. The optional Armoury
sound plays through Windows when a shop alert is due. To use your own local
copy, place armoury-notification.mp3 in %LOCALAPPDATA%\DarktideArsenal and
reload the panel. This audio file is not part of the package.

OPTIONAL ATOMA ACCESS (off by default)
After one game sync, open Atoma next to Buy Me a Coffee for setup instructions.
Enable only with your own valid
Atoma session JSON (Sub, AccessToken and optional RefreshToken). This is an
advanced option. No account password, browser access or sign-in helper.
Fatshark does not support third-party session use. Treat it as a password.
With the tab open and game closed, Arsenal checks due offers directly with
Fatshark and can renew the session. Without renewal, access expires.
The session and online cache are protected with Windows DPAPI under your
Windows user. Anyone running software as that user may access them.
Disconnect and erase removes the local link, without revoking server access.
If in doubt, leave this off and sync through the game.

Target lists are separated by character IDs on this Windows profile.
Sync your usual account first when upgrading. A completely new roster
starts with an empty list. Export your targets before replacing all
characters. Sound and language settings are shared on this device.

Update by closing the panel and game, then running the new EXE. Confirm mod
updates if prompted. Backups of replaced mod versions are in the game folder.
An existing AccountTracker installed outside Arsenal will block setup in
that game folder. Back it up before removing it if you want to switch to
the included version. The first modified load order is backed up in
mods/mod_load_order.before-arsenal.bak.
To change the game folder run "Darktide Arsenal.exe" --select-game.
To uninstall, close Darktide and the panel. Wait 20 seconds, then choose
Uninstall mod in Manage Arsenal.cmd. AccountTracker is moved to a backup.
You may then delete the extracted folder and any shortcut you created.
To erase local settings and targets too, back them up first, then remove
the listed data only if no other AccountTracker installation needs it.

Local data
%LOCALAPPDATA%\DarktideArsenal
%APPDATA%\Fatshark\Darktide\account_snapshot.json (also .bak)
%APPDATA%\Fatshark\Darktide\account_tracker_status.json
%APPDATA%\Fatshark\Darktide\arsenal_language.json
These files are not needed for sharing.
Unofficial community tool. Stat recommendations depend on the build.
