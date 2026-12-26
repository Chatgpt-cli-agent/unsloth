// Opensky's eyes and hands for another program: no Electron, window, bar,
// microphone or model. The host decides what to do and asks its own user for
// permission. The same runner, target checks and drivers as the app still
// stop on a takeover, a cancel or a target that changed.
const { spawn } = require("node:child_process");
const { setTimeout: sleep } = require("node:timers/promises");
const { linux, run } = require("./linux");
const { hyprlandExec, hyprlandEvents } = require("./hyprland-ipc");
const { virtualPointer } = require("./virtual-pointer");
const { readPpm, compare, imageSize } = require("./frame-diff");
const { applications, search } = require("./desktop-apps");
const { permissions } = require("./permissions");
const { pointerMode, movedDuringAction } = require("./input-guard");
const { createScreen } = require("./headless/capture");
const { createRunner, toScreen } = require("./headless/runner");
const { bindTarget, keyboard } = require("./headless/target");
const { createControls } = require("./controls/hyprland");

const ADDRESS = /^0x[1-9a-f][0-9a-f]{0,15}$/i;
const NAME = /^[A-Za-z0-9._:-]+$/;
const changed = (what) =>
  Object.assign(Error("Paused · " + what + " Look again."), {
    code: "TARGET_CHANGED",
  });
const contains = (box, { x, y }) =>
  x >= box.x && y >= box.y && x < box.x + box.width && y < box.y + box.height;
const inside = (a, b) =>
  a.x >= b.x &&
  a.y >= b.y &&
  a.x + a.width <= b.x + b.width &&
  a.y + a.height <= b.y + b.height;
const overlaps = (a, b) =>
  a.x < b.x + b.width &&
  b.x < a.x + a.width &&
  a.y < b.y + b.height &&
  b.y < a.y + a.height;

// Which of two overlapping windows is drawn on top. Hyprland lists windows
// from the bottom to the top.
const above = (a, b) =>
  Number(b.pinned) - Number(a.pinned) ||
  Number(b.fullscreen) - Number(a.fullscreen) ||
  Number(b.floating) - Number(a.floating) ||
  b.order - a.order;

function createEngine({
  env = process.env,
  exec = (file, args, input, signal) => run(file, args, input, signal, env),
  pointer: sensitivity = "standard",
  // Windows this program must never click or type into, such as its own
  // permission prompts.
  forbidden = () => false,
  start,
  delay = sleep,
} = {}) {
  const ask = hyprlandExec(env, exec);
  const hypr = Boolean(env.HYPRLAND_INSTANCE_SIGNATURE);
  const hand = hypr ? virtualPointer(env) : undefined;
  const driver = linux(env, ask, {
    pointer: hand,
    direct: true,
    extra: true,
  });
  const controls = createControls({ env });
  const mode = pointerMode(sensitivity, "linux");
  let events = null;

  const json = async (what, signal) =>
    JSON.parse(await ask("hyprctl", ["-j", what], undefined, signal));
  const dispatch = async (lua, signal) => {
    const answer = String(
      await ask("hyprctl", ["dispatch", lua], undefined, signal),
    ).trim();
    if (answer !== "ok") throw Error("Hyprland rejected the action: " + answer);
  };
  const only = (what) => {
    if (!hypr) throw Error(what + " requires Hyprland.");
  };

  /* What is there. */

  async function displays(signal) {
    if (!hypr) {
      const bounds = await createScreen({ env, exec }).bounds();
      return [
        {
          id: "default",
          bounds,
          scale: 1,
          rotation: 0,
          focused: true,
          signature: JSON.stringify(bounds),
        },
      ];
    }
    return (await driver.outputs(signal)).map((d) => ({
      id: d.label,
      bounds: d.bounds,
      scale: d.scaleFactor,
      rotation: d.rotation,
      focused: Boolean(d.focused),
      signature: d.signature,
    }));
  }
  async function windows(signal) {
    if (!hypr) return [];
    const [clients, monitors] = await Promise.all([
      json("clients", signal),
      json("monitors", signal),
    ]);
    const shown = new Set(
      monitors.flatMap((m) => [m.activeWorkspace?.id, m.specialWorkspace?.id]),
    );
    const names = new Map(monitors.map((m) => [m.id, m.name]));
    const areas = monitors
      .filter((m) => m && !m.disabled && m.name)
      .map((m) => ({
        name: m.name,
        x: m.x,
        y: m.y,
        width: m.width,
        height: m.height,
      }));
    // A floating window moved to another display keeps the monitor Hyprland
    // first gave it until it takes a workspace there, so use where it is.
    const displayOf = (c) => {
      const x = c.at[0] + c.size[0] / 2,
        y = c.at[1] + c.size[1] / 2;
      return (
        areas.find(
          (a) =>
            x >= a.x && y >= a.y && x < a.x + a.width && y < a.y + a.height,
        )?.name ??
        names.get(c.monitor) ??
        null
      );
    };
    return clients
      .filter((c) => c.mapped !== false && ADDRESS.test(c.address))
      .map((c, order) => ({
        id: c.address,
        title: c.title || "",
        appClass: c.class || "",
        pid: c.pid,
        frame: {
          x: c.at[0],
          y: c.at[1],
          width: c.size[0],
          height: c.size[1],
        },
        display: displayOf(c),
        workspace: c.workspace?.name ?? "",
        visible: !c.hidden && (c.pinned || shown.has(c.workspace?.id)),
        floating: Boolean(c.floating),
        fullscreen: Boolean(c.fullscreen),
        pinned: Boolean(c.pinned),
        xwayland: Boolean(c.xwayland),
        focused: c.focusHistoryID === 0,
        order,
        handle: /^[0-9a-f]+$/i.test(c.stableId || "") ? c.stableId : null,
      }));
  }
  async function activeWindow(signal) {
    if (!hypr) return null;
    const { address } = await json("activewindow", signal);
    if (!address) return null;
    return (await windows(signal)).find((w) => w.id === address) ?? null;
  }
  async function windowById(id, signal) {
    const window = (await windows(signal)).find((w) => w.id === id);
    if (!window) throw changed("The window has closed.");
    return window;
  }
  // The window that would get a click at this point.
  const windowAt = (list, point) =>
    list.filter((w) => w.visible && contains(w.frame, point)).sort(above)[0] ??
    null;

  /* Eyes. */

  // Turn "this display, window or region" into a rectangle and the grim
  // arguments that read it. Seeing never moves the focus.
  async function resolve(view = {}, signal) {
    const list = await displays(signal);
    if (view.window) {
      only("Window capture");
      const all = await windows(signal);
      const window = all.find((w) => w.id === view.window);
      if (!window) throw changed("The window has closed.");
      const display = list.find((d) => inside(window.frame, d.bounds));
      if (window.visible && !list.some((d) => overlaps(window.frame, d.bounds)))
        throw Object.assign(Error("The window is outside every display."), {
          code: "OFFSCREEN",
        });
      const covered = all.some(
        (w) =>
          w !== window &&
          w.visible &&
          overlaps(w.frame, window.frame) &&
          above(w, window) < 0,
      );
      // Read it from the screen if it's all there, since that includes its
      // open menus. Otherwise ask the compositor for the window alone.
      const direct = !window.visible || covered || !display;
      return {
        kind: "window",
        bounds: window.frame,
        window,
        onScreen: !direct,
        scale: (display ?? list.find((d) => d.id === window.display))?.scale,
        source:
          direct && window.handle
            ? ["-T", window.handle]
            : ["-g", geometry(window.frame)],
        layout: list.map((d) => d.signature).join(),
      };
    }
    if (view.region) {
      const { x, y, width, height } = view.region;
      const bounds = { x, y, width, height };
      if (
        !Object.values(bounds).every(Number.isSafeInteger) ||
        width < 1 ||
        height < 1
      )
        throw Error("Invalid screen region.");
      const display = list.find((d) => overlaps(bounds, d.bounds));
      if (!display) throw Error("That region is outside every display.");
      return {
        kind: "region",
        bounds,
        onScreen: true,
        scale: display.scale,
        source: ["-g", geometry(bounds)],
        layout: list.map((d) => d.signature).join(),
      };
    }
    const display = view.display
      ? list.find((d) => d.id === view.display)
      : (list.find((d) => d.focused) ?? list[0]);
    if (!display)
      throw Error(
        `No display "${view.display}". Available: ${list.map((d) => d.id).join(", ")}.`,
      );
    return {
      kind: "display",
      display: display.id,
      bounds: display.bounds,
      onScreen: true,
      scale: display.scale,
      source: ["-o", display.id],
      layout: list.map((d) => d.signature).join(),
    };
  }
  const geometry = ({ x, y, width, height }) => `${x},${y} ${width}x${height}`;

  async function grab(area, factor, format, signal) {
    // grim waits for the compositor's next frame, which an idle or switched
    // off display never sends.
    const limit = AbortSignal.timeout(4000);
    const both = signal ? AbortSignal.any([signal, limit]) : limit;
    try {
      return await exec(
        "grim",
        [...area.source, "-s", String(factor), ...format, "-"],
        undefined,
        both,
      );
    } catch (error) {
      signal?.throwIfAborted();
      if (limit.aborted) throw Error("The display did not send a picture.");
      throw error;
    }
  }
  // A picture and the exact rectangle it shows, so positions in it can be
  // used later. At most `maxSide` pixels long and `maxPixels` in all, and
  // never enlarged.
  async function observe(
    view,
    { maxSide = 1440, maxPixels = Infinity, lossless = false, signal } = {},
  ) {
    const area = await resolve(view, signal);
    if (!hypr) {
      const url = await createScreen({ env, exec }).frame(signal);
      const data = Buffer.from(url.slice(url.indexOf(",") + 1), "base64");
      return { data, mimeType: "image/jpeg", ...imageSize(data), view: area };
    }
    const { width, height } = area.bounds;
    const factor = Math.min(
      area.scale || 1,
      maxSide / Math.max(width, height),
      Math.sqrt(maxPixels / (width * height)),
    );
    const data = await grab(
      area,
      factor,
      lossless ? ["-t", "png", "-l", "1"] : ["-t", "jpeg", "-q", "82"],
      signal,
    );
    return {
      data,
      mimeType: lossless ? "image/png" : "image/jpeg",
      ...imageSize(data),
      view: area,
    };
  }
  async function sample(view, signal) {
    if (!hypr) return null;
    const area = await resolve(view, signal);
    const { width, height } = area.bounds;
    const factor = Math.min(1, 320 / Math.max(width, height));
    return readPpm(await grab(area, factor, ["-t", "ppm"], signal));
  }
  // Wait until the picture stops changing. A video never does, so give up.
  async function settle(view, { signal, limit = 1500, still = 0.002 } = {}) {
    const until = performance.now() + limit;
    let last = await sample(view, signal);
    while (last && performance.now() < until) {
      await delay(90, undefined, { signal });
      const next = await sample(view, signal);
      const { ratio } = compare(last, next);
      last = next;
      if (ratio <= still) return { settled: true, sample: last };
    }
    return { settled: false, sample: last };
  }

  /* Hands. */

  async function focus(id, signal) {
    only("Changing the focused window");
    if (!ADDRESS.test(id)) throw Error("Invalid window.");
    if ((await json("activewindow", signal)).address === id) return;
    // A window that has just opened may not take the focus yet, and one
    // dispatch that comes too early is not repeated by waiting alone. Try it
    // again while the window settles, then give up rather than typing blind.
    for (let round = 0; round < 10; round++) {
      await dispatch(`hl.dsp.focus({ window = "address:${id}" })`, signal);
      for (let i = 0; i < 8; i++) {
        if ((await json("activewindow", signal)).address === id) return;
        await delay(25, undefined, { signal });
      }
    }
    throw changed("The window did not take the focus.");
  }

  // Bring the seen rectangle back under the pointer, or refuse. A window may
  // have moved since the picture, but another size means another layout.
  async function aim(view, signal) {
    let area = await resolve(
      view?.kind === "window"
        ? { window: view.window.id }
        : view?.kind === "region"
          ? { region: view.bounds }
          : { display: view?.display },
      signal,
    );
    if (area.kind === "window") {
      const { id } = area.window;
      if (!area.window.focused) await focus(id, signal);
      if (!area.onScreen || !area.window.focused) {
        // Focus alone leaves a floating window behind the others.
        await dispatch(
          `hl.dsp.window.alter_zorder({ mode = "top", window = "address:${id}" })`,
          signal,
        );
        area = await resolve({ window: id }, signal);
        // A workspace slides into place first.
        for (let i = 0; !area.onScreen && i < 20; i++) {
          await delay(25, undefined, { signal });
          area = await resolve({ window: id }, signal);
        }
      }
      if (
        area.bounds.width !== view.bounds.width ||
        area.bounds.height !== view.bounds.height
      )
        throw changed("The window changed size.");
    } else if (view && area.layout !== view.layout)
      throw changed("The displays changed.");
    return area;
  }

  const refuse = (window) => {
    if (window && forbidden(window))
      throw Object.assign(Error("Opensky never sends input to this window."), {
        code: "FORBIDDEN_WINDOW",
      });
  };
  // One batch of Opensky steps, positioned in thousandths of `view`.
  async function act(steps, { view, window, signal } = {}) {
    if (window) await focus(window, signal);
    const area = await aim(view, signal);
    const owner =
      area.window ?? (window ? await windowById(window, signal) : null);
    // Dialogs and menus of the same application count as the target if the
    // picture showed them too. A picture of a covered window doesn't.
    const ours = (w, keys) =>
      !owner ||
      w?.id === owner.id ||
      (w?.pid === owner.pid && (keys || view?.onScreen !== false));
    const screen = {
      bounds: async () => area.bounds,
      cursor: () => driver.cursor(),
      focus: async () =>
        hypr
          ? ((await json("activewindow", signal)).address ?? null)
          : driver.keyboardTarget?.(signal),
    };
    // Text goes out in short parts, so a Stop or takeover ends it quickly.
    const runner = createRunner({
      driver,
      screen,
      platform: "linux",
      pointer: mode,
      chunk: 8,
      extra: true,
      open: () => {
        throw Error("Use launch to open an application.");
      },
    });
    const check = async (step, method) => {
      const now = await resolve(
        area.kind === "window" ? { window: area.window.id } : {},
        signal,
      );
      if (now.layout !== area.layout) throw changed("The displays changed.");
      // Typing doesn't depend on where the window is.
      if (
        area.kind === "window" &&
        !keyboard(step.action) &&
        JSON.stringify(now.bounds) !== JSON.stringify(area.bounds)
      )
        throw changed("The window moved.");
      if (method === "move") return;
      const list = await windows(signal);
      const target = keyboard(step.action)
        ? list.find((w) => w.focused)
        : windowAt(list, await driver.cursor());
      refuse(target);
      if (!ours(target, keyboard(step.action)))
        throw changed(
          keyboard(step.action)
            ? "Another window has the focus."
            : `The window "${target?.title || target?.appClass || "of the desktop"}" is in front of that point.`,
        );
    };
    // A click can move the focus, so what follows it is bound again.
    const parts = [[]];
    for (const step of steps) {
      parts.at(-1).push(step);
      if (step.action?.includes("click")) parts.push([]);
    }
    let last = null;
    for (const part of parts.filter((p) => p.length)) {
      if (last) {
        await delay(40, undefined, { signal });
        if (movedDuringAction(mode, last, await driver.cursor()))
          throw Error("Paused · You took control");
      }
      const bound = await bindTarget(part, screen, { signal, review: false });
      const verify = async (step, method) => {
        await bound.verify(step, method);
        if (hypr) await check(step, method);
      };
      await runner.act(bound.steps, { signal, verify, bounds: area.bounds });
      last = await driver.cursor();
    }
    return { area, pointer: last };
  }

  async function drag(from, to, { view, signal, steps = 14 } = {}) {
    only("Dragging");
    const area = await aim(view, signal);
    const start = toScreen(area.bounds, from),
      end = toScreen(area.bounds, to);
    const list = await windows(signal);
    refuse(windowAt(list, start));
    refuse(windowAt(list, end));
    let expected = start;
    const check = async () => {
      signal?.throwIfAborted();
      if (movedDuringAction(mode, expected, await driver.cursor()))
        throw Error("Paused · You took control");
    };
    await driver.move(start);
    await delay(60, undefined, { signal });
    await check();
    try {
      await hand.move(0, 0);
      await hand.button("left", true);
      await delay(60, undefined, { signal });
      for (let i = 1; i <= steps; i++) {
        await check();
        const next = {
          x: Math.round(start.x + ((end.x - start.x) * i) / steps),
          y: Math.round(start.y + ((end.y - start.y) * i) / steps),
        };
        await hand.move(next.x - expected.x, next.y - expected.y);
        expected = next;
        await delay(14, undefined, { signal });
      }
      await check();
      await delay(60, undefined, { signal });
    } finally {
      await hand.release();
    }
    return { from: start, to: end };
  }

  // Notches to the right, or to the left if negative, where the pointer is.
  async function scrollSideways(notches, { signal } = {}) {
    only("Scrolling sideways");
    refuse(windowAt(await windows(signal), await driver.cursor()));
    signal?.throwIfAborted();
    await hand.wheel(notches, 0, signal);
  }

  // Report where the window really ended up. Hyprland answers "ok" even if a
  // rule or its layout decided otherwise.
  async function place(
    id,
    { x, y, width, height, workspace, display },
    signal,
  ) {
    only("Moving windows");
    const at = `window = "address:${id}"`;
    let window = await windowById(id, signal);
    refuse(window);
    if (workspace != null) {
      const name = String(workspace);
      if (!/^[A-Za-z0-9_:-]+$/.test(name)) throw Error("Invalid workspace.");
      await dispatch(
        `hl.dsp.window.move({ workspace = "${name}", follow = false, ${at} })`,
        signal,
      );
    }
    if (display != null) {
      if (!NAME.test(display)) throw Error("Invalid display.");
      const found = (await displays(signal)).find((d) => d.id === display);
      if (!found) throw Error(`No display "${display}".`);
      const { bounds } = found;
      width ??= Math.min(window.frame.width, Math.round(bounds.width * 0.9));
      height ??= Math.min(window.frame.height, Math.round(bounds.height * 0.9));
      x = bounds.x + Math.round((bounds.width - width) / 2);
      y = bounds.y + Math.round((bounds.height - height) / 2);
    }
    const numbers = [x, y, width, height].filter((n) => n != null);
    if (!numbers.every(Number.isSafeInteger)) throw Error("Invalid position.");
    if (numbers.length && !window.floating)
      await dispatch(`hl.dsp.window.float({ action = "on", ${at} })`, signal);
    if (width != null && height != null)
      await dispatch(
        `hl.dsp.window.resize({ x = ${width}, y = ${height}, ${at} })`,
        signal,
      );
    if (x != null && y != null)
      await dispatch(
        `hl.dsp.window.move({ x = ${x}, y = ${y}, ${at} })`,
        signal,
      );
    await delay(120, undefined, { signal });
    window = await windowById(id, signal);
    const { frame } = window;
    const near = (a, b) => a == null || Math.abs(a - b) <= 2;
    return {
      window,
      exact:
        near(x, frame.x) &&
        near(y, frame.y) &&
        near(width, frame.width) &&
        near(height, frame.height) &&
        (workspace == null || window.workspace === String(workspace)),
    };
  }

  /* Applications and their controls. */

  function find(query) {
    return search(applications(env), query);
  }
  async function launch({ command, args = [], cwd }, signal) {
    signal?.throwIfAborted();
    const before = new Set((await windows(signal)).map((w) => w.id));
    const process = await (start ?? detach)({ command, args, cwd, env });
    return { process, before };
  }
  function detach({ command, args, cwd }) {
    return new Promise((resolve, reject) => {
      const child = spawn(command, args, {
        cwd,
        env,
        detached: true,
        stdio: "ignore",
      });
      child.once("error", () => reject(Error(`Could not open ${command}.`)));
      child.once("spawn", () => {
        child.unref();
        resolve({ pid: child.pid });
      });
    });
  }
  async function newWindow(before, { signal, limit = 10000 } = {}) {
    const until = performance.now() + limit;
    while (performance.now() < until) {
      const window = (await windows(signal)).find((w) => !before.has(w.id));
      if (window) return window;
      await delay(120, undefined, { signal });
    }
    return null;
  }
  async function inspect(id, signal) {
    const window = id ? await windowById(id, signal) : await activeWindow();
    if (!window) return { available: false, window: null, controls: [] };
    const found = await controls.snapshot(window, signal);
    const { frame } = window;
    return {
      ...found,
      window,
      // Thousandths of the window, like a position in its picture.
      controls: (found.controls ?? []).map((c) => ({
        ...c,
        at: {
          x: ((c.x + c.width / 2) * 1000) / frame.width,
          y: ((c.y + c.height / 2) * 1000) / frame.height,
        },
      })),
    };
  }
  async function press(id, control, signal) {
    const window = await windowById(id, signal);
    refuse(window);
    return (await controls.press(window, control, signal)).pressed === true;
  }

  return {
    platform: hypr ? "hyprland" : driver.x11 ? "x11" : "unsupported",
    ready: () => permissions("linux", null, hypr, env),
    displays,
    windows,
    activeWindow,
    window: windowById,
    observe,
    sample,
    settle,
    compare,
    act,
    drag,
    scrollSideways,
    focus,
    place,
    find,
    launch,
    newWindow,
    inspect,
    press,
    cursor: () => driver.cursor(),
    watch(listener) {
      events?.close();
      // Taking a picture announces itself as a screencast.
      const relevant = (name) =>
        name.startsWith("screencast") || listener(name);
      events = hypr ? hyprlandEvents(env, relevant) : null;
      return () => {
        events?.close();
        events = null;
      };
    },
    // Safe at any time, including while a drag is waiting.
    release: async () => hand?.release(),
    async close() {
      events?.close();
      events = null;
      await hand?.release().catch(() => {});
      await hand?.close();
    },
  };
}

module.exports = { createEngine };
