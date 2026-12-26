/**
 * Event-driven Real-Time Error & Unity Monitoring service for Unsloth.
 *
 * Tails authorized logs incrementally (handling log rotation, multiline exceptions,
 * stack traces, duplicate suppression, and source file/line extraction), detects
 * Unity Editor instances and compilation/error states, and delivers meaningful
 * events into active agent turns so Sterling can react during execution.
 */

import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, openSync, readFileSync, readSync, closeSync, statSync, truncateSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);

const ERROR_RE = /\b(error CS\d+|error\[E\d+\]|SyntaxError|TypeError|ReferenceError|NullReferenceException|MissingReferenceException|Exception:|FATAL|panic:|SIGSEGV|SIGABRT|Segmentation fault|Compiler error|Build failed|Asset import failed|FAILED)\b/i;
const WARN_RE = /\b(warning CS\d+|WARNING:|DeprecationWarning|warn:)\b/i;
/** Chatter that says nothing about the person's project: Unity's licence client retries in every log. */
const NOISE_RE = /\bLicensing\b|LicenseClient|\[Licensing::|Curl error \d+|com\.unity\.editor\.headless/i;
/** Errors as programs show them to people, in a window or a dialog. */
const SHOWN_ERROR_RE = /(?:^|\s|\[)(?:fatal|error|exception|traceback|panic)\b\s*(?:\[[^\]]*\]\s*)?[:(!]|\b(?:could not|couldn.t|cannot|can.t|unable to|failed to)\s+\w+|\b(?:permission|access) denied\b|\bno such file\b|\bcommand not found\b|\bhas stopped\b|\bnot responding\b|\bcrashed\b|\bbuild failed\b|\binvalid \w+|\b(?:is|was) not (?:found|valid|allowed)\b/i;
const UNITY_COMPILE_START_RE = /\[?ScriptCompilation\]?|Starting:\s*.*BeeDriver|Refresh completed|Compilation started/i;
const UNITY_COMPILE_DONE_RE = /Reloading assemblies after forced synchronous recompile|Finished compiling|Domain Reload Profiling/i;
const STACK_LINE_RE = /^\s*(at\s+|in\s+|Traceback|\d+:\s*0x|Assets\/.*\.cs\(\d+,\d+\)|File\s+".*",\s*line\s+\d+)/;
const SOURCE_LOC_RE = /([A-Za-z0-9_./-]+\.(?:cs|mjs|js|ts|tsx|py|rs|cpp|h|rt|antt))(?:\((\d+),(\d+)\)|:(\d+)(?::(\d+))?)/;

/** The lines of some visible text that report an error. */
export function errorLines(text) {
  return String(text ?? '').split('\n').map(l => l.trim()).filter(l => l.length > 4 && l.length < 400 && !NOISE_RE.test(l) && (ERROR_RE.test(l) || SHOWN_ERROR_RE.test(l)));
}

/** The same line read twice from a screen is rarely letter for letter the same. */
export function similar(a, b) {
  const pairs = text => {
    const s = String(text).toLowerCase().replace(/\d+/g, '#').replace(/[^\p{L}#]+/gu, '');
    const out = new Map();
    for (let i = 0; i + 1 < s.length; i++) out.set(s.slice(i, i + 2), (out.get(s.slice(i, i + 2)) ?? 0) + 1);
    return { out, size: Math.max(0, s.length - 1) };
  };
  const x = pairs(a), y = pairs(b);
  if (!x.size || !y.size) return x.size === y.size;
  let shared = 0;
  for (const [k, n] of x.out) shared += Math.min(n, y.out.get(k) ?? 0);
  return (2 * shared) / (x.size + y.size) > 0.8;
}

export class ErrorMonitor {
  #pollPromise = null;
  #lastPollAt = 0;
  #lastProcCheckAt = 0;

  constructor({ logPaths = [], pollMs = 2000 } = {}) {
    this.pollMs = pollMs;
    this.customLogPaths = new Set(logPaths);
    this.cursors = new Map(); // path -> { offset, size, ino }
    this.events = [];
    this.maxEvents = 200;
    this.seenRecent = new Map(); // sig -> timestamp
    this.agentCursors = new Map(); // consumer -> last event it heard
    this.appLogs = new Map(); // path -> application, for programs Unsloth opened
    this.onEvent = null;
    this.seq = 0;
    this.timer = null;
    this.#pollPromise = null;
    this.#lastPollAt = 0;
    this.#lastProcCheckAt = 0;
    this.unity = {
      running: false,
      pids: [],
      compiling: false,
      lastLogPath: null,
      errorCount: 0,
      warningCount: 0,
      lastError: null,
    };
  }

  addLogPath(filePath) {
    if (filePath && typeof filePath === 'string') this.customLogPaths.add(filePath);
  }

  defaultUnityLogPaths() {
    const home = homedir();
    const candidates = [
      join(home, '.config', 'unity3d', 'Editor.log'),
      ...this.customLogPaths,
    ];
    return [...new Set(candidates)].filter(p => existsSync(p));
  }

  #pushEvent({ source, severity = 'info', kind = 'log', message, stack = '', file = null, line = null, forAgent = severity === 'error' }) {
    const sig = `${source}|${severity}|${message.slice(0, 140)}`;
    const now = Date.now();
    const prevTs = this.seenRecent.get(sig) || 0;
    if (now - prevTs < 4000) return null; // duplicate suppression within 4s window
    this.seenRecent.set(sig, now);
    if (this.seenRecent.size > 300) {
      for (const [k, ts] of this.seenRecent) {
        if (now - ts > 30_000) this.seenRecent.delete(k);
      }
    }
    const loc = SOURCE_LOC_RE.exec(`${message}\n${stack}`);
    const evt = {
      id: `evt-${++this.seq}-${randomUUID().slice(0, 6)}`,
      seq: this.seq,
      source,
      severity,
      kind,
      message: message.slice(0, 600),
      stack: stack.slice(0, 2000),
      file: file || (loc ? loc[1] : null),
      line: line || (loc ? Number(loc[2] || loc[4]) || null : null),
      timestamp: new Date().toISOString(),
      forAgent,
    };
    this.events.push(evt);
    if (this.events.length > this.maxEvents) this.events.shift();
    if (source === 'unity') {
      if (severity === 'error') { this.unity.errorCount += 1; this.unity.lastError = evt.message; }
      if (severity === 'warning') this.unity.warningCount += 1;
    }
    try { this.onEvent?.(evt); } catch { /* a listener must not lose an event */ }
    return evt;
  }

  /** Something seen on the desktop: a dialog, visible error text, an application that stopped. */
  report(event) { return this.#pushEvent(event); }

  /** Record live stdout/stderr/exit-code events from Unsloth tool execution. The assistant already has its own tools' results, so these are for the panel. */
  pushToolEvent({ tool, stdout = '', stderr = '', exitCode = 0 }) {
    const combined = `${stderr}\n${stdout}`.trim();
    if (exitCode !== 0) {
      return this.#pushEvent({
        source: 'tool',
        severity: 'error',
        kind: 'exit-code',
        forAgent: false,
        message: `${tool || 'command'} exited with code ${exitCode}: ${(stderr || stdout).trim().slice(0, 240)}`,
        stack: combined.slice(0, 1500),
      });
    }
    if (ERROR_RE.test(stderr)) {
      return this.#pushEvent({
        source: 'tool',
        severity: 'error',
        kind: 'stderr',
        forAgent: false,
        message: `${tool || 'command'} reported an error: ${stderr.trim().slice(0, 240)}`,
        stack: stderr.slice(0, 1500),
      });
    }
    if (WARN_RE.test(stderr)) {
      return this.#pushEvent({
        source: 'tool',
        severity: 'warning',
        kind: 'stderr',
        forAgent: false,
        message: `${tool || 'command'} warning: ${stderr.trim().slice(0, 240)}`,
      });
    }
    return null;
  }

  /** Parse a chunk of log text, grouping multiline stack traces with their header error. */
  ingestLogChunk(filePath, text, source = 'log') {
    const lines = String(text ?? '').split(/\r?\n/);
    let currentError = null;
    let traceback = null;
    for (const rawLine of lines) {
      const line = rawLine.trimEnd().replace(/\x1b\[[0-9;]*m/g, '');
      if (NOISE_RE.test(line)) continue;
      // Python prints the error itself last, after an indented trace.
      if (/^Traceback \(most recent call last\)/.test(line)) { traceback = []; continue; }
      if (traceback) {
        if (!line || /^\s/.test(line)) { traceback.push(line); continue; }
        this.#pushEvent({ source, severity: 'error', kind: 'exception', message: line, stack: traceback.filter(Boolean).slice(-8).join('\n') });
        traceback = null;
        continue;
      }
      if (!line) {
        if (currentError) {
          this.#pushEvent(currentError);
          currentError = null;
        }
        continue;
      }
      if (source === 'unity') {
        if (UNITY_COMPILE_START_RE.test(line)) this.unity.compiling = true;
        if (UNITY_COMPILE_DONE_RE.test(line)) this.unity.compiling = false;
      }
      if (currentError && STACK_LINE_RE.test(line)) {
        currentError.stack += (currentError.stack ? '\n' : '') + line;
        continue;
      }
      if (currentError) {
        this.#pushEvent(currentError);
        currentError = null;
      }
      if (ERROR_RE.test(line)) {
        currentError = { source, severity: 'error', kind: source === 'unity' ? 'unity-error' : 'log-error', message: line, stack: '' };
      } else if (WARN_RE.test(line)) {
        this.#pushEvent({ source, severity: 'warning', kind: source === 'unity' ? 'unity-warning' : 'log-warning', message: line });
      }
    }
    if (currentError) this.#pushEvent(currentError);
  }

  /** Incrementally read new bytes from a log file, resetting cleanly on log rotation/truncation. */
  tailFile(filePath, source = 'log') {
    if (!existsSync(filePath)) return 0;
    let st;
    try { st = statSync(filePath); } catch { return 0; }
    const prev = this.cursors.get(filePath);
    let offset = prev ? prev.offset : Math.max(0, st.size - 16_384); // read last 16KB on first attach
    if (prev && (st.size < prev.offset || (prev.ino && st.ino !== prev.ino))) {
      offset = 0; // rotated or truncated
    }
    if (st.size <= offset) {
      this.cursors.set(filePath, { offset: st.size, size: st.size, ino: st.ino });
      return 0;
    }
    const len = Math.min(st.size - offset, 256 * 1024);
    const buf = Buffer.alloc(len);
    const fd = openSync(filePath, 'r');
    try {
      readSync(fd, buf, 0, len, offset);
    } finally {
      closeSync(fd);
    }
    this.cursors.set(filePath, { offset: offset + len, size: st.size, ino: st.ino });
    this.ingestLogChunk(filePath, buf.toString('utf8'), source);
    return len;
  }

  /** Watch what a program Unsloth opened prints, from its first line. */
  addAppLog(filePath, name) { this.appLogs.set(filePath, name); this.cursors.set(filePath, { offset: 0, size: 0, ino: null }); }

  /** The program ended: read what is left, then let go of its log. */
  finishLog(filePath) {
    if (!this.appLogs.has(filePath)) return;
    this.tailFile(filePath, this.appLogs.get(filePath));
    this.appLogs.delete(filePath);
  }

  /** The last lines a program printed. */
  tail(filePath, chars = 700) {
    try {
      const text = readFileSync(filePath, 'utf8').trim();
      return text.length <= chars ? text : text.slice(-chars).replace(/^[^\n]*\n/, '');
    } catch { return ''; }
  }

  async detectUnityProcesses({ force = false } = {}) {
    const now = Date.now();
    if (!force && now - this.#lastProcCheckAt < 10_000) return this.unity;
    this.#lastProcCheckAt = now;
    try {
      const { stdout } = await execFileAsync('pgrep', ['-af', 'Unity'], { timeout: 2000 });
      const pids = stdout.trim().split('\n')
        .filter(l => l && !l.includes('UnityBugReporter') && !l.includes('pgrep'))
        .map(l => Number(l.split(/\s+/)[0]))
        .filter(Boolean);
      this.unity.running = pids.length > 0;
      this.unity.pids = pids;
    } catch {
      this.unity.running = false;
      this.unity.pids = [];
    }
    return this.unity;
  }

  async poll({ force = false } = {}) {
    if (this.#pollPromise) return this.#pollPromise;
    if (!force && Date.now() - this.#lastPollAt < 1000) return;
    this.#pollPromise = (async () => {
      try {
        await this.detectUnityProcesses({ force });
        for (const p of this.defaultUnityLogPaths()) {
          const source = p.includes('unity3d') || p.endsWith('Editor.log') ? 'unity' : 'log';
          if (source === 'unity') this.unity.lastLogPath = p;
          // What was in a log before anyone was watching is history, not news.
          if (!this.cursors.has(p)) { const st = statSync(p); this.cursors.set(p, { offset: st.size, size: st.size, ino: st.ino }); }
          this.tailFile(p, source);
        }
        for (const [p, name] of this.appLogs) {
          this.tailFile(p, name);
          // The program appends, so an emptied log goes on from the start.
          try { if (statSync(p).size > 32 * 1024 * 1024) { truncateSync(p); this.cursors.set(p, { offset: 0, size: 0, ino: null }); } } catch { /* gone */ }
        }
      } finally {
        this.#lastPollAt = Date.now();
        this.#pollPromise = null;
      }
    })();
    return this.#pollPromise;
  }

  start() {
    if (this.timer) return;
    void this.poll();
    this.timer = setInterval(() => { void this.poll(); }, this.pollMs);
    this.timer.unref?.();
  }

  stop() {
    if (this.timer) { clearInterval(this.timer); this.timer = null; }
  }

  /** From now on, `consumer` hears about new events. */
  follow(consumer) { this.agentCursors.set(consumer, this.seq); if (this.agentCursors.size > 200) this.agentCursors.delete(this.agentCursors.keys().next().value); }

  /** Events a consumer has not heard yet and can act on: errors, and dialogs or windows that need it. */
  drainForAgent({ limit = 12, consumer = 'default' } = {}) {
    const since = this.agentCursors.get(consumer) ?? 0;
    this.agentCursors.set(consumer, this.seq);
    return this.events.filter(e => e.seq > since && e.forAgent).slice(-limit);
  }

  getEvents({ limit = 60, severity = null } = {}) {
    const filtered = severity ? this.events.filter(e => e.severity === severity) : this.events;
    return filtered.slice(-limit);
  }

  getSnapshot() {
    return {
      running: Boolean(this.timer),
      unity: { ...this.unity },
      eventCount: this.events.length,
      errorCount: this.events.filter(e => e.severity === 'error').length,
      warningCount: this.events.filter(e => e.severity === 'warning').length,
      watchedLogs: this.defaultUnityLogPaths(),
    };
  }
}
