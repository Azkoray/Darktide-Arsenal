<p align="center">
  <img src="docs/media/nexus_header_880x150.png" alt="Darktide Arsenal" width="880" />
</p>

# Darktide Arsenal

A local browser dashboard and bundled DMF mod (**AccountTracker**) for *Warhammer 40,000: Darktide* on Windows x64. It tracks Brunt's Armoury and Sire Melk offers against your saved inventory and per-character targets, highlights God Roll thresholds, and notifies you when matching items appear.

No Python installation, external server, or account sign-in is required for normal use. Everything runs locally on your PC at http://127.0.0.1:47891/.

<p align="center">
  <img src="docs/media/shot_01_main_dashboard.png" alt="Darktide Arsenal Dashboard" width="880" />
</p>

## What It Does

- **Live Store & Inventory Sync:** Reads character inventory and store stock directly through the bundled **AccountTracker** DMF mod while at character selection or in the Mourningstar.
- **God Roll & Upgrade Detection:** Flags starred rolls, tracks temporary Curio substitutes (+N), and filters by **Recommended**, **God Rolls**, **Curios**, or **All**. Completed purchases are excluded automatically.
- **Per-Character Target Lists:** Manage weapon and Curio targets per character, export lists without personal notes, and import into a mergeable draft before saving.
- **12 Panel Languages:** English, Turkish, German, Spanish, French, Italian, Japanese, Korean, Polish, Portuguese (BR), Russian, and Chinese.
- **Clean Lifecycle:** Closing the last panel tab shuts down the local app after a short delay. Includes Manage Arsenal.cmd for repair, shortcut creation, local diagnostics, or clean uninstall.

<details>
<summary>More Screenshots (Targets, Sync Summary, 12 Languages)</summary>

<p align="center">
  <img src="docs/media/shot_02_manage_targets.png" alt="Manage Item Targets" width="820" /><br/>
  <img src="docs/media/shot_03_sync_status.png" alt="Sync Status Summary" width="820" /><br/>
  <img src="docs/media/shot_04_languages_all_items.png" alt="12 Languages and All Items View" width="820" />
</p>

</details>

## Requirements

1. [Darktide Mod Loader](https://www.nexusmods.com/warhammer40kdarktide/mods/19) (installed and enabled)
2. [Darktide Mod Framework (DMF)](https://www.nexusmods.com/warhammer40kdarktide/mods/8)
3. Windows 10/11 (64-bit)

## Install (Prebuilt Release)

1. Close Darktide and download Darktide-Arsenal-1.0.0-Win64.zip from [Releases](../../releases).
2. Extract the ZIP anywhere outside the game folder and double-click Darktide Arsenal.exe.
3. Confirm your Darktide folder when prompted (the folder containing inaries and mods). Arsenal installs the bundled AccountTracker mod and backs up your original load order to mods/mod_load_order.before-arsenal.bak.
4. Start Darktide and wait at character selection for the first sync. The dashboard opens in your default browser.

> If you already have a standalone AccountTracker installed outside Arsenal, setup stops instead of overwriting it. Back up and remove the old copy first if you want to switch to the bundled version.

## Optional Atoma Access (Off by Default)

For normal use, no sign-in or token is required — Arsenal syncs directly from the game via AccountTracker.

If you also want store checks while Darktide is closed, advanced users can optionally enable **Game mod > Atoma** after one successful game sync by pasting their own session JSON (Sub, AccessToken, and optional RefreshToken) obtained manually from Fatshark's official web portal (https://accounts.atoma.cloud/).

- No Steam/Fatshark password, browser access, or automated sign-in helper is used.
- Session data and cache are encrypted locally with Windows DPAPI under your Windows account and only communicate directly with Fatshark's endpoints.
- Fatshark does not officially support third-party session use — treat session tokens like a password. If in doubt, leave this off and sync exclusively through the game.

## Build From Source

Tested on Windows x64 with Python 3.11 and PyInstaller 6.x (see BUILD.txt for details):

`powershell
python -m PyInstaller --onefile --windowed --noupx --name "Darktide Arsenal" --icon arsenal.ico --add-data "assets;assets" --add-data "mods;mods" --add-data "actions.js;." --add-data "language.js;." --add-data "language.html;." --add-data "en.txt;." --add-data "locale-*.json;." --add-data "dump_db.json;." portable.py
`

## Release Verification (v1.0.0 SHA-256)

`	ext
Darktide-Arsenal-1.0.0-Win64.zip : 2f89b28ae3de4835ddd4d9015128748204e89ba542e060e1927ed50e5b7e9637
Darktide Arsenal.exe             : 11f9087216bb52d6436eb5a7bc2af68a2ab44b9e8fcfd818fee6d95d1cb581b9
`

## License

Released under the [MIT License](LICENSE). Unofficial community tool; not affiliated with Fatshark.

## Support

All features are and will remain free. Optional tip jar if you find the tool useful:

<a href="https://buymeacoffee.com/azkoary">
  <img src="docs/media/buymeacoffee_darktide.png" alt="Buy Me a Coffee" width="204" />
</a>