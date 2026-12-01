# Screenshots

The images in this folder appear in the **See it in action** section of the [main README](../../README.md). Each file shows one state that a newcomer would otherwise have to imagine.

## Before you capture

- Use a fresh user account or a throwaway profile. No personal files, names, hostnames, account e-mail addresses, notifications or tray icons from other apps.
- Use sample material you may publish, such as a public-domain PDF or a configuration file shipped by an Arch package.
- Use the default Lumen theme and English as the interface language.
- Capture one application window with the Lumen screenshot tool or Spectacle. Save as PNG, about 1600 pixels wide. Keep each file under 500 KB.
- Check the image at full size for private information before you commit it.

## Shot list

| File | Application | State to capture | Shows |
| --- | --- | --- | --- |
| `conversation-config.png` | Lumen (conversation) | A configuration file opened with **Open with Lumen** from Files. Mode **Read & review**. The question “Which setting controls where logs are written? Quote the line.” and the answer with the quoted line. | The assistant works from a file you selected and cites it. |
| `conversation-approval.png` | Lumen (conversation) | Mode **Perform tasks**, **Don’t ask again** off. After a read-only check of a failed user service, a request to restart it. The pending tool request with its approval prompt is visible. | Lumen asks before it changes the system. |
| `files-content-search.png` | Lumen Files | Two folder tabs open. Content search (**Ctrl+Shift+F**) with several matches and their surrounding text. | Files works without a model. |
| `reader-annotations.png` | Lumen Reader | A PDF with its outline, one highlight and one margin note. | Reader works without a model. |
| `settings-local-only.png` | Lumen Settings | **Models & resources** with **Processing** set to **Local service only** and a local model selected. | Requests can stay on the computer. |
| `system-troubleshooter.png` (optional) | Lumen Troubleshooter | A completed local check with its results. No model configured. | Diagnostics work when no model can answer. |

## Add the images to the README

The README already contains the image references inside an HTML comment. After you add the files here, remove the comment markers `<!--` and `-->` around the screenshot block in `README.md`. Remove the line of any optional shot you did not take.
