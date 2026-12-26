// A pointer of our own on wlroots-style compositors, spoken directly over the
// Wayland socket. The command line helpers create a device per click, so they
// can't hold a button for a drag, and wlrctl ignores the amount of a scroll.
const net = require("node:net");
const path = require("node:path");

const MANAGER = "zwlr_virtual_pointer_manager_v1";
const BUTTONS = { left: 0x110, right: 0x111, middle: 0x112 };
const TIMEOUT = 2000;

const uint = (value) => {
  const b = Buffer.alloc(4);
  b.writeUInt32LE(value >>> 0);
  return b;
};
const fixed = (value) => {
  const b = Buffer.alloc(4);
  b.writeInt32LE(Math.round(value * 256));
  return b;
};
const string = (value) => {
  const length = Buffer.byteLength(value) + 1;
  const b = Buffer.alloc(4 + Math.ceil(length / 4) * 4);
  b.writeUInt32LE(length);
  b.write(value, 4);
  return b;
};
const message = (id, opcode, ...args) => {
  const body = Buffer.concat(args),
    head = Buffer.alloc(8);
  head.writeUInt32LE(id);
  head.writeUInt16LE(opcode, 4);
  head.writeUInt16LE(8 + body.length, 6);
  return Buffer.concat([head, body]);
};

function connect(file, open) {
  return new Promise((resolve, reject) => {
    const socket = open(file);
    const waiting = new Map(),
      globals = new Map();
    // The compositor rejects an ID that skips one, so number objects in the
    // order they are made: the display is 1 and the registry 2.
    const free = [];
    let next = 3,
      pending = Buffer.alloc(0),
      failure = null;
    const fail = (error) => {
      failure ??= error;
      for (const wake of waiting.values()) wake.reject(failure);
      waiting.clear();
      socket.destroy();
      reject(failure);
    };
    const send = (...parts) => {
      if (failure) throw failure;
      socket.write(message(...parts));
    };
    const sync = () =>
      new Promise((done, refuse) => {
        if (failure) return refuse(failure);
        const id = free.pop() ?? next++;
        const timer = setTimeout(
          () => fail(Error("The Wayland compositor did not answer.")),
          TIMEOUT,
        );
        waiting.set(id, {
          resolve: () => (clearTimeout(timer), done()),
          reject: (error) => (clearTimeout(timer), refuse(error)),
        });
        send(1, 0, uint(id));
      });
    socket.on("error", () => fail(Error("Cannot reach the Wayland session.")));
    socket.on("close", () => fail(Error("The Wayland session closed.")));
    socket.on("data", (data) => {
      pending = Buffer.concat([pending, data]);
      while (pending.length >= 8) {
        const size = pending.readUInt16LE(6);
        if (size < 8) return fail(Error("Invalid Wayland message."));
        if (pending.length < size) return;
        const id = pending.readUInt32LE(0),
          opcode = pending.readUInt16LE(4),
          body = pending.subarray(8, size);
        pending = pending.subarray(size);
        if (id === 1 && opcode === 0)
          return fail(Error("The Wayland compositor rejected the pointer."));
        if (id === 1 && opcode === 1) free.push(body.readUInt32LE(0));
        else if (id === 2 && opcode === 0) {
          const length = body.readUInt32LE(4);
          globals.set(
            body.subarray(8, 8 + length - 1).toString(),
            body.readUInt32LE(0),
          );
        } else if (waiting.has(id)) {
          waiting.get(id).resolve();
          waiting.delete(id);
        }
      }
    });
    socket.on("connect", async () => {
      try {
        send(1, 1, uint(2));
        await sync();
        if (!globals.has(MANAGER))
          throw Error("This compositor has no virtual pointer.");
        const name = uint(globals.get(MANAGER));
        const manager = next++,
          pointer = next++;
        send(2, 0, name, string(MANAGER), uint(1), uint(manager));
        send(manager, 0, uint(0), uint(pointer));
        await sync();
        resolve({
          send: (...parts) => send(pointer, ...parts),
          sync,
          end: () => socket.end(),
          socket,
        });
      } catch (error) {
        fail(error);
      }
    });
  });
}

function virtualPointer(
  env = process.env,
  { open = (file) => net.connect(file) } = {},
) {
  const display = env.WAYLAND_DISPLAY;
  if (!display || !(path.isAbsolute(display) || env.XDG_RUNTIME_DIR)) return;
  const file = path.isAbsolute(display)
    ? display
    : path.join(env.XDG_RUNTIME_DIR, display);
  const held = new Set();
  let link = null;
  function device() {
    if (link) return link;
    const opening = connect(file, open).then((device) => {
      device.socket.unref?.();
      device.socket.once("close", () => {
        if (link === opening) link = null;
      });
      return device;
    });
    opening.catch(() => {
      if (link === opening) link = null;
    });
    return (link = opening);
  }
  const time = () => uint(performance.now());
  async function button(name, down) {
    const code = BUTTONS[name];
    if (!code) throw Error("Unknown mouse button.");
    // Mark it first, so a failure halfway still releases it.
    if (down) held.add(name);
    const { send, sync } = await device();
    // A Stop while the device was opening has already released everything.
    if (down && !held.has(name)) return;
    send(2, time(), uint(code), uint(down ? 1 : 0));
    send(4);
    if (!down) held.delete(name);
    await sync();
  }
  // Relative, so it works across displays with different scales.
  async function move(dx, dy) {
    const { send, sync } = await device();
    send(0, time(), fixed(dx), fixed(dy));
    send(4);
    await sync();
  }
  return {
    button,
    move,
    // Moving by nothing first tells the window where the pointer is. After a
    // focus change a click can otherwise land where the pointer was before.
    async click(name, count = 1, hold = 12) {
      await move(0, 0);
      try {
        for (let i = 0; i < count; i++) {
          await button(name, true);
          await new Promise((done) => setTimeout(done, hold));
          await button(name, false);
        }
      } finally {
        if (held.has(name)) await button(name, false);
      }
    },
    // One event per notch, as from a real wheel. Positive is down or right.
    async wheel(dx, dy, signal, pause = 12) {
      await move(0, 0);
      const { send, sync } = await device();
      for (const [axis, steps] of [
        [0, dy],
        [1, dx],
      ])
        for (let i = 0; i < Math.abs(steps); i++) {
          signal?.throwIfAborted();
          const way = Math.sign(steps);
          send(5, uint(0));
          send(7, time(), uint(axis), fixed(15 * way), uint(way));
          send(4);
          await sync();
          await new Promise((done) => setTimeout(done, pause));
        }
    },
    held: () => [...held],
    async release() {
      const names = [...held];
      held.clear();
      if (!names.length) return;
      const { send, sync } = await device();
      for (const name of names) send(2, time(), uint(BUTTONS[name]), uint(0));
      send(4);
      await sync();
    },
    async close() {
      const current = link;
      link = null;
      (await current?.catch(() => null))?.end();
    },
  };
}

module.exports = { virtualPointer, BUTTONS };
