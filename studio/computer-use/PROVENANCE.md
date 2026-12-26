# OpenSky in Unsloth

Unsloth's Computer Use runs on the engine of [OpenSky](https://github.com/saadkamal/opensky) by Saad Kamal and Opensky contributors, used under the MIT license in `opensky/LICENSE`.

**Vendored from Strata.** This tree was originally written for Strata (`/home/thegrimreaper/Projects/Strata/app/host/server/computer-use`) and is now carried inside Unsloth so that Unsloth does not depend on the Strata repository to see or operate the desktop. Branding and messages were renamed from Strata to Unsloth; behaviour is unchanged.

`opensky/` is OpenSky's own source, unchanged: `app/engine.js` and the files it requires (screen capture, the action runner, the target and takeover checks, the Hyprland, X11 and GNOME drivers, the accessibility adapter, the application list). OpenSky's window, bar, overlay, microphone, speech, model connections and conversation are not part of it, and Unsloth does not start or need the OpenSky application.

- `opensky/SOURCE.json` records the version, the commit and the hash of every file.
- The commit is on the branch `local/strata` of the local OpenSky repository named in Strata's `tools/custom/customizations.json`. `engine.js`, `virtual-pointer.js`, `hyprland-ipc.js`, `frame-diff.js`, `desktop-apps.js`, `virtual-keyboard.py` and `controls/hyprland.js` were written there for this use and are not in upstream OpenSky.
- Do not edit files in `opensky/`. Change them in the OpenSky repository, commit, and re-sync from Strata via `node tools/custom/sync-opensky.mjs`, then copy the result here. Unsloth's `tools/custom/customizations.json` records the vendored copy and its file count.

What Unsloth adds around that folder: `desktop.mjs` (finding windows, keeping pictures, OCR, recording), `service.mjs` (tasks, observation, Stop, Pause and Take over), `monitor.mjs` (errors), `tools.mjs` (the `cu_*` tools) and `server.mjs` (the standalone HTTP MCP server and the MJPEG live view).
