/**
 * Unsloth's desktop: OpenSky's engine, plus what Unsloth adds around it.
 *
 * OpenSky (./opensky, a managed copy of its own source, see PROVENANCE.md) captures, clicks, types, drags, places windows and checks
 * the target before every input. This file finds the window a person means, keeps the pictures the agent has seen so a position in one
 * can be used later, reads text locally, and records.
 */

import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { basename, delimiter, isAbsolute, join } from 'node:path';
import { externalEnvironment } from './external-env.mjs';

const require = createRequire(import.meta.url);
export const OPENSKY_DIR = join(import.meta.dirname, 'opensky');
const TOOLS = ['hyprctl', 'grim', 'wlrctl', 'wtype', 'xdotool', 'tesseract', 'ffmpeg', 'python3'];

function which(name, env) {
  if (isAbsolute(name)) return existsSync(name) ? name : null;
  if (name.includes('/')) return null;
  for (const dir of String(env.PATH || '').split(delimiter)) {
    try { const file = join(dir, name); if (dir && statSync(file).mode & 0o111 && statSync(file).isFile()) return file; } catch { /* not here */ }
  }
  return null;
}

/** The programs this host runs inside: Unsloth's own windows belong to one of them. */
function ancestors(pid = process.pid) {
  const out = new Set();
  for (let at = pid; at > 1 && out.size < 12;) {
    out.add(at);
    try { at = Number(readFileSync(`/proc/${at}/stat`, 'utf8').replace(/^.*\) \S+ /s, '').split(' ')[0]); } catch { break; }
  }
  return out;
}

/** Window titles and application names as people and models write them: one kind of dash, one kind of space. */
const plain = text => String(text ?? '').toLowerCase().replace(/[\u2010-\u2015\u2212]/g, '-').replace(/\s+/g, ' ').trim();

export class DesktopController {
  constructor({ framesDir, recordingsDir, logsDir, env = externalEnvironment(process.env), engine = null } = {}) {
    this.env = env;
    this.framesDir = framesDir;
    this.recordingsDir = recordingsDir;
    this.logsDir = logsDir;
    this.selectedDisplay = null;
    this.maxObservations = 40;
    this.observations = new Map();
    this.recording = null;
    this.loadError = null;
    this.source = null;
    const own = ancestors();
    // Unsloth can never approve its own requests, and a standalone OpenSky is someone else's pair of hands.
    this.forbidden = w => own.has(w.pid) || /^(com\.)?(strata|unsloth)([.-]|$)|^opensky$/i.test(w.appClass);
    this.engine = engine;
    if (!engine) {
      try {
        this.source = JSON.parse(readFileSync(join(OPENSKY_DIR, 'SOURCE.json'), 'utf8'));
        const { createEngine } = require(join(OPENSKY_DIR, 'app', 'engine.js'));
        this.engine = createEngine({ env, forbidden: this.forbidden, start: options => this.#start(options) });
      } catch (e) { this.loadError = e.message; }
    }
    this.capabilities = this.#capabilities();
  }

  #capabilities() {
    const desktop = this.env.XDG_CURRENT_DESKTOP || '';
    const isHyprland = this.engine?.platform === 'hyprland';
    return {
      platform: process.platform,
      sessionType: this.env.WAYLAND_DISPLAY ? 'wayland' : 'x11',
      desktop: desktop || (isHyprland ? 'Hyprland' : 'unknown'),
      isWayland: Boolean(this.env.WAYLAND_DISPLAY),
      isHyprland,
      ready: Boolean(this.engine) && this.engine.platform !== 'unsupported',
      tools: Object.fromEntries(TOOLS.map(name => [name, Boolean(which(name, this.env))])),
    };
  }

  need() {
    if (!this.engine) throw new Error(`OpenSky could not start: ${this.loadError}`);
    return this.engine;
  }

  /* ---------------------------------------------------------- windows --- */

  async listDisplays(signal) {
    return (await this.need().displays(signal)).map(d => ({
      id: d.id, name: d.id, x: d.bounds.x, y: d.bounds.y, width: d.bounds.width, height: d.bounds.height, scale: d.scale, focused: d.focused,
      selected: d.id === this.selectedDisplay,
    }));
  }

  async listWindows(signal) {
    return (await this.need().windows(signal)).map(({ handle, order, recency, ...w }) => ({ ...w, isSelf: this.forbidden(w) || undefined }));
  }

  /** The window someone means by an ID, a title or an application's name. */
  async findWindow(wanted, signal) {
    const all = await this.need().windows(signal);
    const text = plain(wanted);
    if (!text) {
      const active = all.find(w => w.focused && !this.forbidden(w));
      if (active) return active;
      throw new Error('No application window has the focus. Name a window from cu_list_windows.');
    }
    const best = (test) => all.filter(test).sort((a, b) => Number(b.focused) - Number(a.focused) || Number(b.visible) - Number(a.visible) || b.order - a.order)[0];
    const name = w => plain(w.appClass).split('.').at(-1);
    const found = best(w => w.id === text) ?? best(w => plain(w.title) === text) ?? best(w => plain(w.appClass) === text || name(w) === text)
      ?? best(w => plain(w.title).includes(text)) ?? best(w => plain(w.appClass).includes(text));
    if (found) return found;
    const open = all.filter(w => !this.forbidden(w)).map(w => `"${w.title || w.appClass}"`).slice(0, 12).join(', ');
    throw new Error(`No open window matches "${wanted}". Open windows: ${open || 'none'}.`);
  }

  async selectDisplay(id) {
    const found = (await this.listDisplays()).find(d => d.id === id);
    if (!found) throw new Error(`No display "${id}".`);
    this.selectedDisplay = id;
    return { ...found, selected: true };
  }

  /* ------------------------------------------------------------ sight --- */

  /** Take a picture and remember exactly what it shows. */
  async look(view, { maxSide = 1280, maxPixels, lossless = false, signal } = {}) {
    const wanted = view?.window || view?.region || view?.display ? view : { display: this.selectedDisplay || undefined };
    const picture = await this.need().observe(wanted, { maxSide, maxPixels, lossless, signal }).catch(error => {
      // A display that was unplugged since it was chosen.
      if (!view?.display && this.selectedDisplay && /^No display/.test(error.message)) { this.selectedDisplay = null; return this.engine.observe({}, { maxSide, maxPixels, lossless, signal }); }
      throw error;
    });
    const id = `obs-${randomUUID().slice(0, 8)}`;
    mkdirSync(this.framesDir, { recursive: true, mode: 0o700 });
    const path = join(this.framesDir, `${id}.${picture.mimeType === 'image/png' ? 'png' : 'jpg'}`);
    writeFileSync(path, picture.data, { mode: 0o600 });
    const obs = {
      id, path, mimeType: picture.mimeType, sizeBytes: picture.data.length, width: picture.width, height: picture.height,
      hash: createHash('sha256').update(picture.data).digest('hex'), view: picture.view, createdAt: new Date().toISOString(),
    };
    this.observations.set(id, obs);
    while (this.observations.size > this.maxObservations) this.#forget(this.observations.keys().next().value);
    return { obs, buffer: picture.data };
  }

  #forget(id) {
    const old = this.observations.get(id);
    this.observations.delete(id);
    if (old) rmSync(old.path, { force: true });
  }

  getObservation(id) { return this.observations.get(id) || null; }

  /** Where a point given by the agent is, in thousandths of what it was looking at. */
  async locate(x, y, { observation = null, coordinateSpace = null, signal } = {}) {
    if (![x, y].every(Number.isFinite)) throw new Error('x and y must be numbers.');
    if (observation && (coordinateSpace ?? 'image') === 'image') {
      const { width, height, view } = observation;
      if (x < 0 || y < 0 || x > width || y > height) throw new Error(`(${x}, ${y}) is outside the ${width}x${height} picture ${observation.id}. Use pixel positions in that picture.`);
      return { view, x: (x * 1000) / width, y: (y * 1000) / height };
    }
    if (coordinateSpace === 'image') throw new Error('That picture is no longer kept. Take a new one with cu_capture_window or cu_capture_screen.');
    const displays = await this.need().displays(signal);
    if (coordinateSpace === 'physical') {
      const d = displays.find(s => s.id === this.selectedDisplay) ?? displays.find(s => s.focused) ?? displays[0];
      x = d.bounds.x + x / d.scale; y = d.bounds.y + y / d.scale;
    }
    const d = displays.find(({ bounds: b }) => x >= b.x && y >= b.y && x < b.x + b.width && y < b.y + b.height);
    if (!d) throw new Error(`(${x}, ${y}) is outside every display.`);
    return {
      view: { kind: 'display', display: d.id, bounds: d.bounds, layout: displays.map(s => s.signature).join() },
      x: ((x - d.bounds.x) * 1000) / d.bounds.width, y: ((y - d.bounds.y) * 1000) / d.bounds.height,
    };
  }

  /** Text in a picture, read on this computer. */
  async readText(view, { signal, data = null } = {}) {
    if (!this.capabilities.tools.tesseract) throw new Error('Reading text needs tesseract.');
    const image = data ?? (await this.need().observe(view, { maxSide: 2880, lossless: true, signal })).data;
    // Sparse layouts such as dialogs and toolbars need the page mode that looks for text anywhere, in reading order.
    const out = await this.#pipe('tesseract', ['-', '-', '--psm', '3', '--dpi', '110'], image, { timeout: 15_000, signal });
    return out.toString('utf8').split('\n').map(l => l.trimEnd()).filter(l => /[\p{L}\p{N}]/u.test(l)).join('\n');
  }

  #pipe(file, args, input, { timeout = 10_000, signal } = {}) {
    return new Promise((resolve, reject) => {
      const limit = AbortSignal.timeout(timeout);
      const child = spawn(file, args, { env: { ...this.env, OMP_THREAD_LIMIT: '2' }, stdio: ['pipe', 'pipe', 'ignore'], signal: signal ? AbortSignal.any([signal, limit]) : limit });
      const parts = [];
      child.stdout.on('data', d => parts.push(d));
      child.on('error', reject);
      child.on('close', code => (code === 0 ? resolve(Buffer.concat(parts)) : reject(new Error(`${file} stopped with code ${code}.`))));
      child.stdin.on('error', () => {});
      child.stdin.end(input);
    });
  }

  /* ----------------------------------------------------- applications --- */

  /** A program on the PATH with its arguments, or an installed application by the name people use for it. */
  resolveApp(command, args = []) {
    const wanted = String(command ?? '').trim();
    if (!wanted) throw new Error('Name the application to open.');
    const file = which(wanted, this.env);
    const [entry] = this.need().find(wanted);
    // "files" is also a word. A real program wins only if no installed application has exactly that name.
    if (file && !(entry && !args.length && plain(entry.name) === plain(wanted))) return { name: basename(wanted), command: file, args, windowClass: basename(wanted) };
    if (!entry) {
      const like = [...new Set(wanted.toLowerCase().split(/[^\p{L}\p{N}]+/u).filter(w => w.length > 2).flatMap(w => [w, w.slice(0, 4)]).flatMap(w => this.need().find(w)).map(a => a.name))].slice(0, 8);
      throw new Error(`"${wanted}" is not an installed application or a program on this computer.${like.length ? ` Installed applications like it: ${like.join(', ')}.` : ' Try the name of an installed application, such as "Files" or "Calculator".'}`);
    }
    const [program, ...rest] = entry.command;
    if (entry.terminal) return { name: entry.name, command: which('xdg-terminal-exec', this.env) ?? 'xdg-terminal-exec', args: [program, ...rest, ...args], windowClass: entry.windowClass };
    return { name: entry.name, command: program, args: [...rest, ...args], windowClass: entry.windowClass || entry.id };
  }

  /** What an application prints goes to a file only this user can read, so a crash or an error in it can be reported. */
  #start({ command, args, cwd, env }) {
    mkdirSync(this.logsDir, { recursive: true, mode: 0o700 });
    const log = join(this.logsDir, `${basename(command).replace(/[^\w.-]/g, '_')}-${Date.now()}.log`);
    const fd = openSync(log, 'a', 0o600);
    return new Promise((resolve, reject) => {
      const child = spawn(command, args, { cwd: cwd || env.HOME, env, detached: true, stdio: ['ignore', fd, fd] });
      const ended = new Promise(done => child.once('exit', (code, signal) => done({ code, signal })));
      child.once('error', e => { rmSync(log, { force: true }); reject(new Error(`Could not open ${command}: ${e.code || e.message}`)); });
      child.once('spawn', () => { child.unref(); resolve({ pid: child.pid, log, ended }); });
    }).finally(() => closeSync(fd));
  }

  async detectConflictingProcesses() {
    const windows = this.engine ? await this.engine.windows().catch(() => []) : [];
    const pids = windows.filter(w => /^opensky$/i.test(w.appClass)).map(w => w.pid);
    return { openskyRunning: pids.length > 0, count: pids.length, pids };
  }

  /* -------------------------------------------------------- recording --- */

  startRecording({ display = null, fps = 5, limitMs = 10 * 60_000 } = {}) {
    if (this.recording) return { ok: true, alreadyRecording: true, path: this.recording.path };
    if (!this.capabilities.tools.ffmpeg) throw new Error('Recording needs ffmpeg.');
    mkdirSync(this.recordingsDir, { recursive: true, mode: 0o700 });
    const path = join(this.recordingsDir, `rec-${Date.now()}.mp4`);
    const proc = spawn('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'image2pipe', '-c:v', 'mjpeg', '-use_wallclock_as_timestamps', '1', '-i', '-', '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2', '-r', String(fps), '-pix_fmt', 'yuv420p', path], { env: this.env, stdio: ['pipe', 'ignore', 'ignore'] });
    const recording = { proc, path, display: display || this.selectedDisplay || 'focused', startedAt: new Date().toISOString(), stopped: false };
    recording.done = new Promise(done => { proc.once('close', done); proc.once('error', done); });
    proc.stdin.on('error', () => { recording.stopped = true; });
    this.recording = recording;
    void (async () => {
      const until = Date.now() + limitMs;
      while (!recording.stopped && Date.now() < until) {
        const at = performance.now();
        try { const { data } = await this.need().observe({ display: display || this.selectedDisplay || undefined }, { maxSide: 1600 }); if (!recording.stopped) proc.stdin.write(data); } catch { /* a display that is off has no frame */ }
        await new Promise(r => setTimeout(r, Math.max(20, 1000 / fps - (performance.now() - at))));
      }
      if (this.recording === recording) this.recording = null;
      proc.stdin.end();
    })();
    return { ok: true, path, startedAt: recording.startedAt };
  }

  async stopRecording() {
    const { recording } = this;
    if (!recording) return null;
    recording.stopped = true;
    this.recording = null;
    await Promise.race([recording.done, new Promise(r => setTimeout(r, 5000))]);
    return { path: recording.path, startedAt: recording.startedAt, stoppedAt: new Date().toISOString() };
  }

  async close() {
    await this.stopRecording();
    for (const id of [...this.observations.keys()]) this.#forget(id);
    await this.engine?.close();
  }
}
