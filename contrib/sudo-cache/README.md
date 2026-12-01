# Optional: global sudo cache

**Lumen does not need this, and no installer runs it.** It is a manual tweak for people who let OpenCode run `sudo` commands and want fewer password prompts.

## What it changes

- Adds `/etc/sudoers.d/20-opencode-sudo-cache` with `timestamp_type=global` and `timestamp_timeout=15`.
- Adds a graphical password prompt (`ksshaskpass` or another askpass) to `/etc/sudo.conf`, if none is set. The line is marked `# Added by lumen`.

## Why you probably should not use it

By default, sudo remembers your password only in the terminal where you typed it. With this file, sudo remembers it for your whole user for 15 minutes. During that time, every process you run can use sudo without asking: other terminals, background jobs, scripts and AI agents.

## Install

```sh
sudo contrib/sudo-cache/install-sudo-cache.sh
```

The script shows a warning and asks before it changes anything. It checks the sudoers file with `visudo -cf` first. If the check fails, nothing changes.

## Remove

```sh
sudo contrib/sudo-cache/install-sudo-cache.sh --uninstall
```

This removes the sudoers file and the askpass line the script added. An askpass line you set yourself stays.
