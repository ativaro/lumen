# Install and update Lumen Desktop

## Before you begin

Use **Arch Linux or CachyOS, KDE Plasma 6 and a regular user account**. Sign in to a graphical Plasma session. You need internet access for the initial download and any missing packages. Lumen uses your existing desktop session and display manager. Lumen Desktop uses GPL-3.0-only. Both installers include the license, an index and the collected third-party notices. A user installation places them in the installation prefix (normally `~/.local/share/lumen/`), and the Arch package uses `/usr/share/licenses/lumen/`. [License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

Install Git if your terminal does not recognize the `git` command:

```bash
sudo pacman -S --needed git
```

## One-command installation

From a directory that does not already contain a `lumen` folder, run as your regular user:

```bash
git clone --branch main --single-branch https://github.com/ativaro/lumen.git && bash lumen/bootstrap.sh
```

If you already have the checkout, run `bash bootstrap.sh` from its root. The installer asks for administrator access to install missing dependencies, including CMake, Make, the C++ compiler and the Qt development libraries. It can use an existing Rust toolchain (1.92 or newer) or install Arch's Rust package. The first installation compiles the native components, writes the user bundle under `$XDG_DATA_HOME/lumen` (usually `~/.local/share/lumen`) and then opens the welcome screen. **Open file** takes you straight to Reader. For the remaining options, select **Set up Lumen**.

1. **Choose a language.** English and German are available. The system-language option uses German for German locales and English otherwise.
2. **Set up a model** if you want assistant answers. Select an available provider and model. File browsing, reading and system monitoring are ready independently.
3. **Add speech** if you want dictation or read-aloud. The wizard can prepare local speech recognition and a voice. Dictation language is a separate setting.
4. **Choose your layout.** Activate the Lumen desktop to apply its panels, theme, wallpaper and decorations. Continue without activating it to keep your current layout. Activation saves the previous configuration and reports the backup location.

Start **Lumen** from the application menu. You can return to the wizard through **Settings → Setup**, or run `lumen-setup-wizard`. A user install also provides `~/.local/share/lumen/bin/lumen-setup-wizard`.

## Install the package

For a system-wide Arch package, build it from a release checkout as a regular user:

```bash
sudo pacman -S --needed base-devel git
git clone --branch v1.2.0-241 --single-branch https://github.com/ativaro/lumen.git
cd lumen && ./packaging/arch/build-package.sh --install
lumen-setup-wizard
```

The build script refuses a checkout with uncommitted changes, so the package always matches a commit.

The package declares its desktop dependencies, including `plasma-workspace`. Its installer may request administrator authorization. To apply the Lumen layout from a terminal instead of the wizard, use `lumen-desktop-setup --apply --replace-panels` inside the target user's Plasma session. This replaces that user's panels. For the user-only path use bootstrap above.

## What the installer changes

This section lists what the user installation (`bootstrap.sh` and `install.sh`) and the Arch package change on your system, and how each change is removed. Line links point to the scripts in this checkout.

### Packages

| Change | Source | Removed by uninstall |
| --- | --- | --- |
| Refuses to run as root. Administrator rights are requested only for package installation. | [bootstrap.sh#L28-L31](bootstrap.sh#L28-L31) | Not applicable |
| Installs Git if it is missing, with `sudo pacman -S --needed --noconfirm`. | [bootstrap.sh#L51](bootstrap.sh#L51) | No. Packages stay installed. |
| Installs missing desktop and build packages with `sudo pacman -S --needed --noconfirm`. The list is in [bootstrap.sh#L60-L61](bootstrap.sh#L60-L61) and [native-build-deps.sh#L3-L10](packaging/arch/native-build-deps.sh#L3-L10). `rust` is added only when no working `cargo` and `rustc` are found. | [bootstrap.sh#L62-L65](bootstrap.sh#L62-L65) | No |
| Checks the build packages again and installs missing ones with `pkexec pacman -S --needed --noconfirm`. | [install.sh#L54-L60](install.sh#L54-L60) | No |

Run `pacman -T` with the listed packages first if you want to see what is missing before you start.

### Files in your home folder

| Change | Source | Removed by `uninstall.sh` |
| --- | --- | --- |
| Program files, native binaries, license files and a copy of `uninstall.sh` in `~/.local/share/lumen`. | [install.sh#L117-L179](install.sh#L117-L179) | Yes, the whole folder ([uninstall.sh#L147](uninstall.sh#L147)) |
| Application entries in `~/.local/share/applications`, shortcut entries in `~/.local/share/kglobalaccel`, Dolphin service menus in `~/.local/share/kio/servicemenus`, a KRunner plugin and two D-Bus session services. | [install.sh#L196](install.sh#L196), [install-transaction.py#L44-L70](packaging/install-transaction.py#L44-L70) | Yes ([uninstall.sh#L74-L96](uninstall.sh#L74-L96)), except `lumen-code.desktop`, `lumen-system.desktop` and `lumen-toggle.desktop` in `applications` |
| Application icons in `~/.local/share/icons/hicolor/scalable/apps`. | [install.sh#L194](install.sh#L194) | Partly. 15 of 27 icons remain, for example `lumen-files.svg` and `lumen-settings.svg`. |
| Plasma widgets `org.lumen.notificationhost`, `org.lumen.clipboard` and `org.lumen.jobs` in `~/.local/share/plasma/plasmoids`. They are installed, not added to a panel. | [install.sh#L156-L171](install.sh#L156-L171) | Yes ([uninstall.sh#L56-L63](uninstall.sh#L56-L63)) |
| KWin script `lumen-window-placement` in `~/.local/share/kwin/scripts`. | [install.sh#L172-L178](install.sh#L172-L178) | Yes, and unloaded from KWin ([uninstall.sh#L64-L69](uninstall.sh#L64-L69)) |
| Lumen Plasma themes and window decorations in `~/.local/share/plasma/desktoptheme` and `~/.local/share/aurorae/themes`, one per design in [appearance_tokens.py#L5](files/appearance_tokens.py#L5). Eleven wallpapers in `~/.local/share/wallpapers`. The active desktop is not changed. | [install.sh#L266](install.sh#L266), [lumen_desktop_setup.py#L142-L153](files/lumen_desktop_setup.py#L142-L153) | No |

### Login items and background services

| Change | Source | Removed by `uninstall.sh` |
| --- | --- | --- |
| `~/.config/autostart/lumen-versions.desktop` starts the file version watcher at each login. | [install.sh#L199](install.sh#L199) | Yes ([uninstall.sh#L102](uninstall.sh#L102)) |
| `~/.config/autostart/lumen-krunner-runner.desktop` activates the KRunner plugin at login. An existing modified copy is kept. | [install-transaction.py#L66-L67](packaging/install-transaction.py#L66-L67), [#L109-L110](packaging/install-transaction.py#L109-L110) | Yes, if unchanged ([uninstall.sh#L98-L101](uninstall.sh#L98-L101)) |
| systemd user units in `~/.config/systemd/user`: `lumen-topbar.service`, `lumen-search-ready.service`, `lumen-server-connector.service`, `lumen-jobs.service` and `.timer`, `lumen-watch.service` and `.timer`. The installer writes the files but does not enable or start them. Skip the watch timer with `--no-timer`. | [install.sh#L196-L198](install.sh#L196-L198), [#L245-L260](install.sh#L245-L260) | Yes, disabled, stopped and deleted ([uninstall.sh#L32-L47](uninstall.sh#L32-L47)) |

### Settings

| Change | Source | Removed by `uninstall.sh` |
| --- | --- | --- |
| OpenCode: adds the MCP server `cachyos` to `~/.config/opencode/opencode.jsonc` and copies the commands `/fix`, `/sync` and `/sysreport` and the skills `lumen-admin` and `lumen-projects`. The file is rewritten as plain JSON, so existing comments in it are lost. Skip this step with `--no-mcp`. | [install.sh#L213-L220](install.sh#L213-L220), [lumen-setup#L95-L141](bin/lumen-setup#L95-L141) | Yes, through `lumen-setup --uninstall` ([uninstall.sh#L141-L144](uninstall.sh#L141-L144), [lumen-setup#L71-L92](bin/lumen-setup#L71-L92)). Comments are not restored. |
| Sets Lumen as the default handler for `lumen-server:` links. | [install.sh#L316](install.sh#L316) | No. The association stays in your MIME settings and points to a removed entry. |
| File chooser: only if Lumen Files is already your default folder app, registers it as the file chooser in `~/.config/xdg-desktop-portal/kde-portals.conf`. On a first installation nothing changes. | [install.sh#L317](install.sh#L317), [lumen-files-integration#L53-L61](bin/lumen-files-integration#L53-L61) | Yes, the previous value is restored ([uninstall.sh#L49-L51](uninstall.sh#L49-L51)) |
| Window decoration: only if an older Lumen decoration is active, switches it to the current one. The previous value is saved in `~/.local/state/lumen/settings-backups`. | [install.sh#L266](install.sh#L266), [lumen_desktop_theme.py#L47-L61](files/lumen_desktop_theme.py#L47-L61) | No |
| Rebuilds the KDE service cache with `kbuildsycoca6`. | [install.sh#L204-L211](install.sh#L204-L211) | Rebuilt again ([uninstall.sh#L105](uninstall.sh#L105)) |

### Changes you choose later

These happen only when you select them in the wizard or Settings, or run the command yourself.

- **Lumen desktop layout.** `install.sh --desktop` or `lumen-desktop-setup --apply` replaces panels, theme, wallpaper and window decorations after saving a backup. See [Recover the previous desktop](#recover-the-previous-desktop). `uninstall.sh` does not restore the layout.
- **Keyboard shortcut groups.** `lumen-desktop-setup --<group>-shortcuts` takes over Plasma shortcuts and saves a receipt. `uninstall.sh` returns these shortcuts first ([uninstall.sh#L13-L31](uninstall.sh#L13-L31)).
- **Lumen notifications.** `uninstall.sh` restores KDE notifications before it removes files ([uninstall.sh#L53-L55](uninstall.sh#L53-L55)).

### What stays after uninstall

`uninstall.sh` keeps your data and the installed packages:

- `~/.local/state/lumen`, Lumen's data folder ([lumen_paths.py#L12-L13](files/lumen_paths.py#L12-L13)), including the settings backups
- `~/.cache/lumen`
- `~/.config/Lumen`, the application settings
- the items marked “No” above

### System package

The Arch package installs under `/usr` and `/etc`. In addition to the user-level pieces above, it contains:

| Change | Source | Removed by |
| --- | --- | --- |
| System service `lumen-agentd` running as root, with a system D-Bus policy. Off by default and not started on demand: it runs only after you turn it on (see [Optional extras](#optional-extras)). | [PKGBUILD#L117](packaging/arch/PKGBUILD#L117), [#L191](packaging/arch/PKGBUILD#L191), [#L258-L261](packaging/arch/PKGBUILD#L258-L261), [org.lumen.Agent.conf](system/dbus-1/org.lumen.Agent.conf), [lumen-agentd.py#L1-L19](system/lumen-agentd.py#L1-L19) | Disabled before removal ([lumen.install#L97-L98](packaging/arch/lumen.install#L97-L98)), files removed by `pacman -R` |
| System timer `lumen-watch.timer`, not enabled. | [PKGBUILD#L192-L193](packaging/arch/PKGBUILD#L192-L193) | Disabled before removal |
| User units for all accounts in `/usr/lib/systemd/user`, not enabled. | [PKGBUILD#L195-L207](packaging/arch/PKGBUILD#L195-L207), [#L254-L255](packaging/arch/PKGBUILD#L254-L255) | `notify`, `digest`, `nightly` and `jobs` are disabled globally and for logged-in users ([lumen.install#L99-L103](packaging/arch/lumen.install#L99-L103)). `topbar`, `search-ready` and `server-connector` are not in that list. Files removed by `pacman -R`. |
| Login items in `/etc/xdg/autostart` for every user: the KRunner plugin and the file version watcher. | [PKGBUILD#L184-L187](packaging/arch/PKGBUILD#L184-L187) | `pacman -R` |
| Folder `/var/lib/lumen`. | [PKGBUILD#L275](packaging/arch/PKGBUILD#L275) | Kept with its contents ([lumen.install#L106-L109](packaging/arch/lumen.install#L106-L109)) |

The package changes no user settings during installation. The OpenCode entry is added when a user runs `lumen-setup`. Run `lumen-setup --uninstall` as that user before `sudo pacman -R lumen`.

### Optional extras

Neither installer enables these. Turn them on only if you want them.

**System integration (`lumen-agentd`, package only).** A small service that runs as root. While it runs, any local process can read a system summary (CPU, memory, disk, GPU, failed units) and the last watchdog findings, and can ask it to run the system watchdog once. Settings → Services & reports uses it to start a system check. Without it, Lumen works normally and the check button tells you the service is off.

```sh
sudo systemctl enable --now lumen-agentd.service   # turn on
sudo systemctl disable --now lumen-agentd.service  # turn off
```

You can also switch it in Settings → Services & reports. Versions before this change could start it on demand through D-Bus. That activation file is gone, so a service you never enabled stays off after the upgrade.

**Global sudo cache (`contrib/sudo-cache/`).** A manual tweak for people who let OpenCode run `sudo`. It makes sudo remember your password for your whole user for 15 minutes, so every process you run can use sudo without asking in that time. Lumen does not need it. Read [contrib/sudo-cache/README.md](contrib/sudo-cache/README.md) before you use it.

## Interface language

Select the language in **Settings → Lumen → Interface language**. Reopen applications after the change. Panels pick it up when restarted or at next login. KDE dialogs follow the desktop language. To try one launch in English, use `LUMEN_LANGUAGE=en lumen`.

## AI engine and personal settings

The wizard detects the compatible OpenCode engine and offers available models. Connect an API-key provider in setup, or use the provider's supported OpenCode sign-in flow. Choose a model belonging to an account or local endpoint you can actually use. Seeing a model in the list only confirms that it is listed. Send a short question to test the connection. Provider quotas and charges depend on your account.

Local microphone recognition uses whisper.cpp. Spoken replies and Reader use an installed Piper voice. Transcribed conversation prompts still go to your chosen model. You can install or revisit speech components later in Setup. Files can also enable optional image search, OCR and the document workshop. [Files guide](files/README.md)

## Native updates

Open **Lumen Updater** from the application menu, the topbar or Settings, or run `lumen-updater`. Check for updates, review the selected components, then choose **Update all**. Linux package and Flatpak updates are separate choices. Reopen applications after the update. Plasma panel components may need a fresh login.

Each installation retains its recorded repository. GitHub is the fallback for installations without a recorded source. A system install and a user install with conflicting sources must be updated separately. If the installed updater launcher is missing, use a checkout of **your installation's source** and run `bash bin/lumen-updater` as your desktop user. This opens the updater using the existing desktop runtime.

### Optional desktop integrations

Changing the default folder app to Lumen Files can also enable its file picker in compatible apps. A separate picker choice takes precedence. To reverse the automatic choice, select the previous folder app and start a fresh desktop portal session. [Picker setup and recovery](files/README.md#use-files-from-another-app)

Use **Keyboard shortcuts** in Lumen Settings to review current assignments. With the matching Lumen integrations active, **Super+Space** opens Search, **Super+Esc** opens System activity, **Super+P** opens the display switcher and **Super+V** opens the clipboard view. Global keys depend on your existing assignments. You can return a group to Plasma independently. For example, run `lumen-desktop-setup --restore-system-shortcuts` to return the system-monitor shortcut. Run `lumen-desktop-setup --help` for the individual groups.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Git refuses to clone | Check the repository URL and your internet connection. Run `git ls-remote https://github.com/ativaro/lumen.git HEAD` to check whether Git can reach the source. A successful check prints a commit ID and `HEAD`. |
| Setup is missing from the menu | Use the full user-bundle path given above. Confirm that installation completed and you are signed in as the same user. |
| No model replies | Open **Settings → Setup → AI connection**. Check the selected provider, its credentials, the model and the reported connection stage. |
| The model list stays empty or the engine exits | Use **Copy diagnostics** on the connection page. Review it before sharing. It includes versions, the failing stage and status codes. It omits credentials, prompts and raw provider responses. Copying does not upload it. |
| The engine reports an incompatible session database | Lumen checks the existing schema. For the known incompatible layout, the managed engine uses a separate `lumen-v1.db` and preserves the old store. Reconnect credentials if needed. Keep original databases, especially when diagnosing corruption or lock errors. |
| A document is visible but has no selectable text | A scan can display as an image. Use the optional OCR step in the Files document workshop and open the new output in Reader. |
| A window still has the old language or controls | Close and reopen that application. Panel changes can take effect on the next login. |

## Screen companion

Open **Lumen Companion**, select one window, enter a goal and review its preview. Sending a capture needs a vision-capable model. Optional change monitoring waits for stable changes, checks at most once every five seconds and pauses after 30 requests or 20 minutes. If window protection cannot be determined, use manual approval. Minimizing, pausing or closing the companion stops capture. A provider can retain submitted images according to its terms.

## Recover the previous desktop

Activation prints the backup directory under `~/.local/state/lumen/settings-backups/`. Keep that exact path. Log out of Plasma, switch to a text console and run the following with your printed path:

```bash
lumen-desktop-setup --restore /path/to/printed/backup
```

Log in to Plasma again. The restore command refuses to overwrite an active Plasma session.

## Uninstall

For a user installation, run `./uninstall.sh` from its checkout. For the system package, run `lumen-setup --uninstall` as the desktop user and then `sudo pacman -R lumen`. Restore your previous layout separately if desired. Back up personal files and records before changing your installation.

[Guide index](docs/README.md)
