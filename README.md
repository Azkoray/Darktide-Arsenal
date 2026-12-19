<p align="center">
  <img src="docs/media/nexus_header_880x150.png" alt="Darktide Arsenal" width="880" />
</p>

# Darktide Arsenal

[Nexus Mods](https://www.nexusmods.com/warhammer40kdarktide/mods/1842)

A local browser dashboard and bundled DMF mod (**AccountTracker**) for *Warhammer 40,000: Darktide* on Windows x64. It tracks Brunt's Armoury and Sire Melk offers against your saved inventory and per-character targets, highlights God Roll thresholds, and notifies you when matching items appear.

No Python installation, external server, or account sign-in is required for normal use. Everything runs locally on your PC at http://127.0.0.1:47891/.

<p align="center">
  <img src="docs/media/shot_01_main_dashboard_v101.jpg" alt="Darktide Arsenal Dashboard" width="880" />
</p>

Game item names are synchronized from the game catalog; unlocalized technical entries are excluded.

## What It Does

- **Live Store & Inventory Sync:** Reads character inventory and store stock directly through the bundled **AccountTracker** DMF mod while at character selection or in the Mourningstar.
- **God Roll & Upgrade Detection:** Flags starred rolls, tracks temporary Curio substitutes (+N), and filters by **Recommended**, **God Rolls**, **Curios**, or **All**. Completed purchases are excluded automatically.
- **Per-Character Target Lists:** Manage weapon and Curio targets per character, export lists without personal notes, and import into a mergeable draft before saving.
- **12 Panel Languages:** English, Turkish, German, Spanish, French, Italian, Japanese, Korean, Polish, Portuguese (BR), Russian, and Chinese.
- **Clean Lifecycle:** Closing the last panel tab shuts down the local app after a short delay. Includes Manage Arsenal.cmd for repair, shortcut creation, local diagnostics, or clean uninstall.

<details>
<summary>More Screenshots (Targets, Sync Summary, 12 Languages)</summary>

<p align="center">
  <img src="docs/media/shot_02_manage_targets_v101.jpg" alt="Manage Item Targets" width="820" /><br/>
  <img src="docs/media/shot_03_sync_status_v101.jpg" alt="Sync Status Summary" width="820" /><br/>
  <img src="docs/media/shot_04_languages_clock_v101.jpg" alt="12 Languages and Clock Format" width="820" />
</p>

</details>

## Requirements

1. [Darktide Mod Loader](https://www.nexusmods.com/warhammer40kdarktide/mods/19) (installed and enabled)
2. [Darktide Mod Framework (DMF)](https://www.nexusmods.com/warhammer40kdarktide/mods/8)
3. Windows 10/11 (64-bit)

## Install (Prebuilt Release)

1. Close Darktide and download Darktide-Arsenal-1.0.1-Win64.zip from [Releases](../../releases).
2. Extract the ZIP anywhere outside the game folder and double-click Darktide Arsenal.exe.
3. Confirm your Darktide folder when prompted (the folder containing binaries and mods). Arsenal installs the bundled AccountTracker mod and backs up your original load order to mods/mod_load_order.before-arsenal.bak.
4. Start Darktide and wait at character selection for the first sync. The dashboard opens in your default browser.

> If you already have a standalone AccountTracker installed outside Arsenal, setup stops instead of overwriting it. Back up and remove the old copy first if you want to switch to the bundled version.

## Optional Atoma Access (Off by Default)

For normal use, no sign-in or token is required — Arsenal syncs directly from the game via AccountTracker.

To check stores while Darktide is closed, open **Atoma** next to **Buy Me a Coffee** after one successful game sync and follow the guide. Paste your own session JSON (Sub, AccessToken, and optional RefreshToken) from Fatshark's official web portal (https://accounts.atoma.cloud/) into the local panel. The Atoma menu shows scan progress, the next scheduled check, and retry times.

- No Steam/Fatshark password, browser access, or automated sign-in helper is used.
- Session data and cache are encrypted locally with Windows DPAPI under your Windows account and only communicate directly with Fatshark's endpoints.
- Fatshark does not officially support third-party session use — treat session tokens like a password. If in doubt, leave this off and sync exclusively through the game.

## Panel Settings

Choose a 12-hour or 24-hour clock in the language menu. The bell controls visual alerts and optional local Armoury audio independently. The game audio file is not included.

## Build From Source

Tested on Windows x64 with Python 3.11 and PyInstaller 6.x (see BUILD.txt for details):

~~~powershell
python -m PyInstaller --onefile --windowed --noupx --version-file arsenal-version.txt --name "Darktide Arsenal" --icon arsenal.ico --add-data "assets/*.jpg;assets" --add-data "mods;mods" --add-data "actions.js;." --add-data "language.js;." --add-data "language.html;." --add-data "en.txt;." --add-data "locale-*.json;." --add-data "dump_db.json;." portable.py
~~~

## Release Verification (v1.0.1 SHA-256)

~~~text
Darktide-Arsenal-1.0.1-Win64.zip : bff0f9d7c3d18d2317c29df32e1fe060aaf7d53a99a5837898c83d23dfd861c9
Darktide Arsenal.exe             : 5fbee9b0e0db506e38bee55f72407e15735d6ea331cebc83622e49c451383c8c
~~~

## License

Released under the [MIT License](LICENSE). Unofficial community tool; not affiliated with Fatshark.

## Support

All features are and will remain free. Optional tip jar if you find the tool useful:

<a href="https://buymeacoffee.com/azkoary">
  <img src="docs/media/buymeacoffee_darktide.png" alt="Buy Me a Coffee" width="204" />
</a>
