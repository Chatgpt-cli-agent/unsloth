// hyprctl without a process per question. The answers are the same text, so
// the Linux driver can use either.
const net = require("node:net");
const path = require("node:path");

const TIMEOUT = 5000;
const MAX = 16 * 1024 * 1024;

function folder(env) {
  const signature = env.HYPRLAND_INSTANCE_SIGNATURE;
  if (!signature || !env.XDG_RUNTIME_DIR || !/^[\w.-]+$/.test(signature))
    return null;
  return path.join(env.XDG_RUNTIME_DIR, "hypr", signature);
}

// "hyprctl -j monitors" is "j/monitors" on the socket.
function requestText(args) {
  const json = args[0] === "-j";
  const [command, ...rest] = json ? args.slice(1) : args;
  return (json ? "j/" : "/") + [command, ...rest].join(" ");
}

function request(file, text, signal, open = net.connect) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(signal.reason);
    const socket = open(file),
      parts = [];
    let size = 0;
    const stop = () => done(signal.reason);
    function done(error) {
      clearTimeout(timer);
      signal?.removeEventListener("abort", stop);
      socket.destroy();
      if (error) reject(error);
      else resolve(Buffer.concat(parts));
    }
    const timer = setTimeout(
      () => done(Error("Hyprland did not answer.")),
      TIMEOUT,
    );
    signal?.addEventListener("abort", stop, { once: true });
    socket.on("connect", () => socket.write(text));
    socket.on("data", (data) => {
      size += data.length;
      if (size > MAX) return done(Error("Hyprland sent too much data."));
      parts.push(data);
    });
    socket.on("end", () => done());
    socket.on("error", () => done(Error("Cannot reach Hyprland.")));
  });
}

function hyprlandExec(env, exec) {
  const dir = folder(env);
  if (!dir) return exec;
  const file = path.join(dir, ".socket.sock");
  return (command, args, stdin, signal) =>
    command === "hyprctl"
      ? request(file, requestText(args), signal)
      : exec(command, args, stdin, signal);
}

// Window changes as they happen: opened, closed, focused, renamed or urgent.
function hyprlandEvents(env, onEvent, open = net.connect) {
  const dir = folder(env);
  if (!dir) return null;
  let closed = false,
    socket,
    retry,
    text = "";
  function start() {
    if (closed) return;
    text = "";
    socket = open(path.join(dir, ".socket2.sock"));
    socket.unref?.();
    socket.setEncoding("utf8");
    socket.on("data", (data) => {
      const lines = (text + data).split("\n");
      text = lines.pop().slice(-65536);
      for (const line of lines) {
        const at = line.indexOf(">>");
        if (at > 0) onEvent(line.slice(0, at), line.slice(at + 2));
      }
    });
    socket.on("error", () => {});
    socket.on("close", () => {
      if (closed) return;
      retry = setTimeout(start, 2000);
      retry.unref?.();
    });
  }
  start();
  return {
    close() {
      closed = true;
      clearTimeout(retry);
      socket.destroy();
    },
  };
}

module.exports = { hyprlandExec, hyprlandEvents, requestText, request };
