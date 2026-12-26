// Linux input is deliberately unprivileged. Never interpolate a prompt into a shell.
const path = require("node:path");
const { execFile, spawn } = require("node:child_process");
const { homedir } = require("node:os");
const { gnome, isGnomeWayland } = require("./gnome");
const { normalizeShortcut, extraKeys } = require("./commands");
const { waylandCommands, scrollSteps } = require("./wayland");

function run(file, args, stdin, signal, env = process.env) {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const child = execFile(
      file,
      args,
      {
        encoding: "buffer",
        timeout: 6000,
        maxBuffer: 48 * 1024 * 1024,
        signal,
        env,
      },
      (error, out) => {
        // execFile reports an abort before the helper exits. Its key events
        // must finish before the caller can safely release a partial chord.
        if (signal?.aborted && error?.code === "ABORT_ERR")
          return child.once("close", () => reject(signal.reason));
        if (signal?.aborted) return reject(signal.reason);
        if (error)
          return reject(
            Error(
              error.code === "ENOENT"
                ? "Install " + file + " to use this command."
                : file + " failed. Check your desktop session and permissions.",
            ),
          );
        resolve(out);
      },
    );
    // The clipboard owner outlives wl-copy and inherits its stderr pipe.
    if (file === "wl-copy") child.stderr.destroy();
    child.stdin.on("error", () => {});
    child.stdin.end(stdin);
  });
}
const symbols = {
  enter: "Return",
  tab: "Tab",
  backspace: "BackSpace",
  space: "space",
  escape: "Escape",
  delete: "Delete",
  home: "Home",
  end: "End",
  left: "Left",
  up: "Up",
  down: "Down",
  right: "Right",
  pageup: "Prior",
  pagedown: "Next",
  "-": "minus",
  "=": "equal",
  ",": "comma",
  ".": "period",
  "/": "slash",
  "[": "bracketleft",
  "]": "bracketright",
};
const modifiers = {
  ctrl: "ctrl",
  primary: "ctrl",
  alt: "alt",
  shift: "shift",
  meta: "super",
};
const extras = Object.fromEntries(
  extraKeys.map((key) => [key, key[0].toUpperCase() + key.slice(1)]),
);
function chord(value, extra = false) {
  const parts = normalizeShortcut(value)
    .split("+")
    .map((s) => s.trim());
  const key = parts.pop();
  if (
    parts.length > 4 ||
    parts.some((k) => !Object.hasOwn(modifiers, k)) ||
    (!/^[a-z0-9]$/.test(key) &&
      !Object.hasOwn(symbols, key) &&
      !(extra && Object.hasOwn(extras, key)))
  )
    throw Error("Unsupported shortcut");
  return {
    mods: parts.map((k) => modifiers[k]),
    key: symbols[key] || (extra && extras[key]) || key,
  };
}
const apps = {
  files: ["xdg-open", homedir()],
  browser: ["xdg-open", "https://www.google.com"],
  mail: ["xdg-email"],
  calculator: ["gnome-calculator"],
  calendar: ["gnome-calendar"],
  notes: ["obsidian"],
  chrome: ["chromium"],
  music: ["spotify"],
  spotify: ["spotify"],
  slack: ["slack"],
  camera: ["snapshot"],
  settings: ["omarchy-menu"],
  textedit: ["gnome-text-editor"],
  notepad: ["gnome-text-editor"],
};
const gnomeApps = { ...apps, settings: ["gnome-control-center"] };
function launch(name, list = apps) {
  if (!Object.hasOwn(list, name)) throw Error("Unknown Linux application");
  const [bin, ...args] = list[name];
  return new Promise((resolve, reject) => {
    const child = spawn(bin, args, { stdio: "ignore", detached: true });
    child.once("error", () =>
      reject(Error("Could not open " + bin + ". Is it installed?")),
    );
    child.once("spawn", () => {
      child.unref();
      resolve();
    });
  });
}
// Hyprland gives every new window the keyboard, fades windows out and lets the
// mouse pick the one that gets the keys. The bar comes back during a request,
// so it would take the keys, end up in the next picture and pause the request
// when the mouse passes over it. These rules cover Opensky's own windows only.
// They live in the running compositor, never in a file, and a reload drops them.
const barRules = `
if not opensky_quiet then
  local function rule(name, effects)
    effects.name = name
    effects.match = { title = "^Opensky$", xwayland = true }
    return hl.window_rule(effects)
  end
  rule("opensky-steady", {
    no_anim = true,
    no_follow_mouse = true,
    focus_on_activate = true,
    no_initial_focus = false,
  })
  opensky_quiet = rule("opensky-quiet", { enabled = false, no_initial_focus = true })
end`;
// The bar still gets the keyboard when somebody opens it, so this ends by itself.
const quietBar = `${barRules}
opensky_quiet:set_enabled(true)
hl.timer(function() opensky_quiet:set_enabled(false) end, { timeout = 400, type = "oneshot" })`;
// Changing the focus moves the pointer to the middle of the window. Put it back
// if it was over that window. Elsewhere, it would take the keyboard along.
const giveBack = (window) => `
local at = hl.get_cursor_pos()
hl.dispatch(hl.dsp.focus({ ${window} }))
local now = hl.get_active_window()
if at and now and at.x >= now.at.x and at.y >= now.at.y
  and at.x < now.at.x + now.size.x and at.y < now.at.y + now.size.y then
  hl.dispatch(hl.dsp.cursor.move({ x = at.x, y = at.y }))
end`;

// The app sets none of these options. engine.js sets all three.
// `pointer` is a virtual pointer that can hold a button and scroll an exact
// amount. `direct` has the compositor send shortcuts to the focused window
// from the real keyboard layout, because apps can ignore or misread the ones
// from wtype's temporary layout, and also types in XWayland windows, through
// X itself. `extra` accepts the function keys.
function linux(env = process.env, exec = run, { pointer, direct, extra } = {}) {
  if (isGnomeWayland(env)) {
    const driver = gnome();
    return {
      ...driver,
      launch: (name) => launch(name, gnomeApps),
      async press(value) {
        const names = normalizeShortcut(value).split("+");
        chord(names.join("+"));
        await driver.press(names);
      },
    };
  }
  const hypr = Boolean(env.HYPRLAND_INSTANCE_SIGNATURE);
  const x11 = Boolean(
    env.DISPLAY &&
    !hypr &&
    !env.WAYLAND_DISPLAY &&
    (!env.XDG_SESSION_TYPE || env.XDG_SESSION_TYPE === "x11"),
  );
  function supported() {
    if (!hypr && env.WAYLAND_DISPLAY)
      throw Error("Input requires GNOME, Hyprland or an X11 session.");
  }
  async function dispatch(expr, ...options) {
    const output = await exec("hyprctl", ["dispatch", expr], ...options);
    if (output.toString().trim() !== "ok")
      throw Error("Hyprland rejected the action. Check your Hyprland version.");
  }
  // Runs in one go, so nothing can come in between. Never put text in it that
  // came from a window or a model.
  async function script(lua, signal, allowMissingLast = false) {
    const output = await exec("hyprctl", ["eval", lua], undefined, signal);
    if (
      allowMissingLast &&
      /^warning: =\[C\]:-1: hl\.focus: window not found$/.test(
        output.toString().trim(),
      )
    )
      return false;
    if (output.toString().trim() !== "ok")
      throw Error("Hyprland rejected the action. Check your Hyprland version.");
  }
  // After wtype, an input method can leave the compositor with a keyboard that
  // only has the keys of that text. A shortcut sent from it is not found, or
  // read as another key, so press it on a keyboard with the whole layout.
  async function fullKeyboard(mods, key, signal) {
    let keyboards;
    try {
      keyboards = JSON.parse(
        await exec("hyprctl", ["-j", "devices"], undefined, signal),
      ).keyboards;
    } catch {
      signal?.throwIfAborted();
    }
    const main = keyboards?.find((k) => k.main);
    if (main?.active_keymap !== "error") return false;
    const file = path
      .join(__dirname, "virtual-keyboard.py")
      .replace("app.asar" + path.sep, "app.asar.unpacked" + path.sep);
    const layout = [
      main.layout || "us",
      main.variant || "",
      main.options || "",
    ];
    signal?.throwIfAborted();
    // Never stopped halfway, which would leave the key down.
    await exec("python3", ["-I", file, ...layout, mods.join(","), key]);
    return true;
  }
  async function hyprWindow(signal) {
    const data = await exec(
      "hyprctl",
      ["-j", "activewindow"],
      undefined,
      signal,
    );
    signal?.throwIfAborted();
    let window;
    try {
      window = JSON.parse(data);
    } catch {
      // A parse error may include the title of a private document.
      return null;
    }
    const { pid, address, xwayland } = window ?? {};
    const [x, y, width, height] = [window?.at, window?.size].flat();
    return Number.isSafeInteger(pid) &&
      pid > 0 &&
      typeof address === "string" &&
      /^0x[1-9a-f][0-9a-f]{0,15}$/i.test(address)
      ? { pid, address, xwayland, frame: { x, y, width, height } }
      : null;
  }
  function target(window) {
    return window && window.pid !== process.pid
      ? window.pid + ":" + window.address
      : null;
  }
  // Use the compositor's logical layout. XWayland may report the same
  // connectors in a completely different arrangement and pixel scale.
  const changed = "Display changed. Ask again.";
  async function outputs(signal) {
    const data = await exec("hyprctl", ["-j", "monitors"], undefined, signal);
    signal?.throwIfAborted();
    let list;
    try {
      list = JSON.parse(data);
    } catch {
      throw Error("Cannot read the Wayland session.");
    }
    if (!Array.isArray(list)) throw Error(changed);
    const names = new Set(),
      ids = new Set();
    const displays = list
      .filter((m) => m && !m.disabled && (!m.mirrorOf || m.mirrorOf === "none"))
      .map((m, i) => {
        const { name, x, y, width, height, scale, transform = 0, focused } = m;
        const id = m.id ?? i;
        if (
          !name ||
          typeof name !== "string" ||
          names.has(name) ||
          ids.has(id) ||
          !Number.isSafeInteger(id) ||
          ![x, y, width, height, transform].every(Number.isSafeInteger) ||
          width <= 0 ||
          height <= 0 ||
          !Number.isFinite(scale) ||
          scale <= 0
        )
          throw Error(changed);
        names.add(name);
        ids.add(id);
        const rotated = transform % 2 === 1;
        const bounds = {
          x,
          y,
          width: Math.round((rotated ? height : width) / scale),
          height: Math.round((rotated ? width : height) / scale),
        };
        return {
          id,
          label: name,
          bounds,
          workArea: bounds,
          scaleFactor: scale,
          rotation: (transform % 4) * 90,
          focused,
          signature: JSON.stringify([
            name,
            id,
            m.serial,
            x,
            y,
            width,
            height,
            scale,
            transform,
          ]),
        };
      });
    if (!displays.length) throw Error(changed);
    const primary = env.OPENSKY_HYPRLAND_MONITOR;
    return displays.sort(
      (a, b) =>
        Number(b.label === primary) - Number(a.label === primary) ||
        a.id - b.id,
    );
  }
  async function hyprMonitor(signal, display) {
    const list = await outputs(signal);
    const selected = display
      ? list.find((d) => d.signature === display.signature)
      : list.length === 1
        ? list[0]
        : list.find((d) => d.focused);
    if (!selected) throw Error(changed);
    return { name: selected.label, ...selected.bounds };
  }
  async function focusOutput(display, signal) {
    const { name } = await hyprMonitor(signal, display);
    if (!/^[A-Za-z0-9._-]+$/.test(name)) throw Error(changed);
    await dispatch(
      'hl.dsp.focus({ monitor = "' + name + '" })',
      undefined,
      signal,
    );
    const active = (await outputs(signal)).find((d) => d.focused);
    if (!active || active.signature !== display.signature) throw Error(changed);
  }
  // Which window has the keyboard and where. Hyprland measures it on its own
  // display, and Electron can count in other units there.
  async function hyprWindowAt(signal, display) {
    const [window, bounds] = await Promise.all([
      hyprWindow(signal),
      hyprMonitor(signal, display),
    ]);
    const source = target(window);
    const { x, y, width, height } = window?.frame ?? {};
    return source && [x, y].every(Number.isInteger) && width > 0 && height > 0
      ? { source, frame: window.frame, bounds }
      : null;
  }
  async function x11Focus(signal) {
    // Ask X for the actual input focus. A window manager's active window
    // can lag behind it, and the focused child may have no WM_CLASS.
    const id = (
      await exec("xdotool", ["getwindowfocus", "-f"], undefined, signal)
    )
      .toString()
      .trim();
    // X11 reserves None (0) and PointerRoot (1) for non-window focus.
    return /^[1-9]\d{0,9}$/.test(id) &&
      Number(id) > 1 &&
      Number(id) <= 0xffffffff
      ? id
      : null;
  }
  // Which window that is and where. X11 has one coordinate space for all
  // displays. Undefined if no window has the keyboard, and null if it's unclear.
  async function windowAt(signal) {
    const focused = await x11Focus(signal);
    if (!focused) return;
    // The keys can go to a tiny window inside the one people see, as in Java
    // apps. Without -f, xdotool looks for the outer one.
    const found = (
      await exec(
        "xdotool",
        ["getwindowfocus", "getwindowgeometry", "--shell"],
        undefined,
        signal,
      )
    )
      .toString()
      .split(/\r?\n/);
    const [window, x, y, width, height] = [
      "WINDOW",
      "X",
      "Y",
      "WIDTH",
      "HEIGHT",
    ].map((name) => {
      const fields = found.filter((line) => line.startsWith(name + "="));
      if (fields.length !== 1) return NaN;
      const value = fields[0].slice(name.length + 1);
      return /^-?\d{1,10}$/.test(value) ? Number(value) : NaN;
    });
    if (focused !== (await x11Focus(signal))) return null;
    return window > 1 &&
      window <= 0xffffffff &&
      [x, y].every(Number.isInteger) &&
      width > 0 &&
      height > 0
      ? { source: String(window), frame: { x, y, width, height } }
      : null;
  }
  return {
    hypr,
    x11,
    wayland: waylandCommands(env, exec),
    preferZen: env.OPENSKY_BROWSER === "zen",
    openZen: (url) =>
      launch("zen", {
        zen: ["zen-browser", ...(url ? ["--new-tab", url] : ["--browser"])],
      }),
    launch: (name, newWindow = false) =>
      launch(
        name,
        name === "browser" && env.OPENSKY_BROWSER === "zen"
          ? {
              browser: [
                "zen-browser",
                ...(newWindow
                  ? ["--new-window", "about:blank"]
                  : ["--browser"]),
              ],
            }
          : hypr && newWindow && name === "chrome"
            ? { chrome: ["chromium", "--new-window"] }
            : apps,
      ),
    typing: () => false,
    keyboardTarget: hypr
      ? async (signal) => target(await hyprWindow(signal))
      : env.WAYLAND_DISPLAY
        ? undefined
        : x11Focus,
    ...(hypr && { windowAt: hyprWindowAt }),
    ...(x11 && {
      windowAt,
      frame: async (signal) => {
        const at = await windowAt(signal);
        return at && at.frame;
      },
    }),
    // Electron's X11 shortcut can't reach a native Wayland client.
    approvalKeys: hypr
      ? async (signal) => (await hyprWindow(signal))?.xwayland === true
      : undefined,
    async activeWindow(signal) {
      if (!hypr) return null;
      const window = await hyprWindow(signal);
      return window && { pid: window.pid, address: window.address };
    },
    // Without a window, the one before Opensky's gets the keyboard. A window
    // comes from activeWindow, which checks its address.
    async release(signal, window) {
      if (hypr)
        return script(
          giveBack(
            window ? `window = "address:${window.address}"` : "last = true",
          ),
          signal,
          !window,
        );
    },
    ...(hypr && {
      steady: (preferred) => {
        const pin =
          preferred &&
          preferred === env.OPENSKY_HYPRLAND_MONITOR &&
          /^[A-Za-z0-9._-]+$/.test(preferred);
        return script(
          pin
            ? barRules +
                '\nif not opensky_bar_monitor then opensky_bar_monitor = hl.window_rule({ name = "opensky-bar-monitor", match = { title = "^Opensky$", xwayland = true }, monitor = "' +
                preferred +
                '" }) end'
            : barRules,
        );
      },
      quiet: (signal) => script(quietBar, signal),
      outputs,
      focusOutput,
      frame: async (signal) => (await hyprWindow(signal))?.frame,
    }),
    async cursor() {
      const { x, y } = JSON.parse(await exec("hyprctl", ["-j", "cursorpos"]));
      if (!Number.isFinite(x) || !Number.isFinite(y))
        throw Error("Cannot read the Hyprland pointer.");
      return { x, y };
    },
    monitor: hyprMonitor,
    async screenshot(output, signal) {
      return exec(
        "grim",
        ["-o", output, "-t", "png", "-l", "1", "-"],
        undefined,
        signal,
      );
    },
    async move({ x, y }) {
      supported();
      if (!Number.isSafeInteger(x) || !Number.isSafeInteger(y))
        throw Error("Invalid pointer coordinates.");
      if (hypr)
        return dispatch("hl.dsp.cursor.move({ x = " + x + ", y = " + y + " })");
      await exec("xdotool", ["mousemove", String(x), String(y)]);
    },
    async click(_, button, count) {
      supported();
      // Ctrl and Shift may still be down after keyboard approval. Let xdotool
      // clear them for each input, including wheel events and plain text.
      if (hypr && pointer) await pointer.click(button, count);
      else if (hypr) {
        for (let i = 0; i < count; i++)
          await exec("wlrctl", ["pointer", "click", button]);
      } else
        await exec("xdotool", [
          "click",
          "--clearmodifiers",
          "--repeat",
          String(count),
          button === "right" ? "3" : "1",
        ]);
    },
    async scroll(dy) {
      supported();
      if (!dy) return;
      const steps = scrollSteps(dy);
      if (hypr && pointer) await pointer.wheel(0, steps);
      else if (hypr)
        await exec("wlrctl", ["pointer", "scroll", String(steps), "0"]);
      else
        await exec("xdotool", [
          "click",
          "--clearmodifiers",
          "--repeat",
          String(Math.abs(steps)),
          "--delay",
          "12",
          dy > 0 ? "5" : "4",
        ]);
    },
    async press(value, signal, expected) {
      supported();
      signal?.throwIfAborted();
      const { mods, key } = chord(value, extra);
      const window =
        hypr && (expected || direct) ? await hyprWindow(signal) : null;
      if (hypr && expected && target(window) !== expected)
        throw Error("Paused · The target changed. Ask again.");
      signal?.throwIfAborted();
      // A shortcut sent from a keyboard that lost its layout is rejected or
      // arrives as another key. Press it on a complete one instead, Super
      // shortcuts included, since the compositor itself is then answering.
      if (hypr && direct && (await fullKeyboard(mods, key, signal))) return;
      // Shortcuts with Super are for the desktop itself, not for a window.
      if (direct && window && !mods.includes("super"))
        return dispatch(
          `hl.dsp.send_shortcut({ mods = "${mods.join(" ").toUpperCase()}", key = "${key}", window = "address:${window.address}" })`,
        );
      if (hypr) {
        const wtypeMods = mods.map((m) => (m === "super" ? "logo" : m));
        await exec("wtype", [
          ...wtypeMods.flatMap((m) => ["-M", m]),
          "-k",
          key,
          ...wtypeMods.reverse().flatMap((m) => ["-m", m]),
        ]);
        return;
      }
      try {
        await exec(
          "xdotool",
          ["key", "--clearmodifiers", [...mods, key].join("+")],
          undefined,
          signal,
        );
      } catch (error) {
        // Stop can land between key down and key up. Only release keys in
        // this shortcut, in reverse order, without the cancelled signal.
        if (signal?.aborted)
          await exec("xdotool", ["keyup", key, ...mods.reverse()]);
        throw error;
      }
    },
    async type(text, signal, expected, check) {
      supported();
      signal?.throwIfAborted();
      if (hypr) {
        // A guard can wait on a different helper. Ask the compositor who
        // owns the keyboard after that wait, just before sending the text.
        if (check) await check();
        signal?.throwIfAborted();
        const window = await hyprWindow(signal);
        const current = target(window);
        if (
          !current ||
          (expected && expected !== current) ||
          typeof window.xwayland !== "boolean"
        )
          throw Error("Paused · The target changed. Ask again.");
        // wtype's temporary keyboard layout can produce unrelated characters
        // in XWayland. Never redirect the text to another display or clipboard.
        if (window.xwayland && !direct)
          throw Error("Paused · Open the app in Wayland mode to type.");
        signal?.throwIfAborted();
        if (!window.xwayland) return exec("wtype", ["-"], text, signal);
        // X can still have wtype's layout and lose the first Shift. A tap of
        // Shift alone types nothing and brings the real layout back. Neither
        // is stopped halfway, which would leave a key down and repeating.
        await exec("xdotool", ["key", "shift"]);
        await exec("xdotool", ["type", "--delay", "12", "--file", "-"], text);
      } else {
        // xdotool temporarily maps characters outside the keyboard layout.
        // Give the receiving app time to read the key before it is unmapped.
        await exec(
          "xdotool",
          ["type", "--clearmodifiers", "--delay", "12", "--file", "-"],
          text,
          signal,
        );
      }
    },
  };
}
module.exports = { linux, chord, run };
