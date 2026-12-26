const { execFile } = require("node:child_process");

// Controls of one window on Hyprland, where X11's stacking checks in linux.js
// don't apply. The compositor says which window it is and where; AT-SPI only
// answers for positions inside that window. Values and typed text are never
// read, and private-looking names are left out, as in linux.js.
const helper = String.raw`
import dbus, hashlib, json, re, sys, time
from collections import deque

ACCESSIBLE = 'org.a11y.atspi.Accessible'
COMPONENT = 'org.a11y.atspi.Component'
ACTION = 'org.a11y.atspi.Action'
REGISTRY = ('org.a11y.atspi.Registry', '/org/a11y/atspi/accessible/root')
ROLES = {7: 'checkbox', 8: 'checkbox', 11: 'combobox', 32: 'listitem', 35: 'menuitem', 37: 'tab',
         43: 'button', 44: 'radio', 45: 'radio', 52: 'spinbutton', 61: 'textbox', 62: 'togglebutton',
         79: 'textbox', 88: 'link', 129: 'button', 130: 'switch'}
TOGGLES = {'checkbox', 'radio', 'switch', 'togglebutton'}
WINDOWS = {2, 16, 23, 68, 69}
DIALOGS = {2, 16}
LABEL = 29
PASSWORD = 40
SHOWN = (1 << 25) | (1 << 30)
ENABLED = (1 << 8) | (1 << 24)
DEAD = (1 << 6) | (1 << 15) | (1 << 27)
CHECKED = 1 << 4
FOCUSED = 1 << 12
SELECTED = 1 << 23
PRIVATE = re.compile(r'@|://|www\.|(?:\d[ -]?){6}|[\w+=/-]{24}|\b(?:sk-|gh[pousr]_|xox[baprs]-)|'
                     r'\b(?:bearer|otp|password|passcode|secret|token|api[ _-]?key|verification code)\b', re.I)
until = time.monotonic() + 2.5

def call(obj, method, signature='', *args, interface=ACCESSIBLE):
    if time.monotonic() > until:
        raise TimeoutError()
    return bus.call_blocking(*obj, interface, method, signature, args, timeout=0.3)

def prop(obj, name, interface=ACCESSIBLE):
    return call(obj, 'Get', 'ss', interface, name, interface='org.freedesktop.DBus.Properties')

def state(obj):
    low, high = call(obj, 'GetState')
    return int(low) | (int(high) << 32)

def children(obj):
    return [tuple(c) for c in call(obj, 'GetChildren')][:256]

def identity(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]

def clean(name, limit=96):
    name = ' '.join(str(name).split())
    return '' if len(name) > limit or not name.isprintable() or PRIVATE.search(name) else name

def find(pid, title, width, height):
    # A process can own several windows. The title decides, then the size.
    found = []
    for app in children(REGISTRY):
        if not app[0].startswith(':'):
            continue
        try:
            owner = bus.call_blocking('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                      'GetConnectionUnixProcessID', 's', (app[0],), timeout=0.3)
            if owner != pid:
                continue
            for win in children(app):
                role = int(call(win, 'GetRole'))
                bits = state(win)
                if role not in WINDOWS or bits & SHOWN != SHOWN or bits & DEAD:
                    continue
                _, _, w, h = map(int, call(win, 'GetExtents', 'u', 1, interface=COMPONENT))
                found.append(((str(prop(win, 'Name')) == title) * 2 + (abs(w - width) <= 80 and abs(h - height) <= 80), win, role))
        except (dbus.DBusException, TypeError, ValueError):
            continue
    found.sort(key=lambda f: -f[0])
    if not found or (len(found) > 1 and found[0][0] == found[1][0]):
        return None, None
    return found[0][1], found[0][2]

def walk(win):
    pending = deque([win])
    seen = {win}
    while pending:
        obj = pending.popleft()
        try:
            bits = state(obj)
            if bits & SHOWN != SHOWN or bits & DEAD:
                continue
            role = int(call(obj, 'GetRole'))
            yield obj, role, bits
            if role == PASSWORD:
                continue
            for child in children(obj):
                if child[0] == win[0] and child not in seen and len(seen) < 1500:
                    seen.add(child)
                    pending.append(child)
        except dbus.DBusException:
            continue

def describe(obj, role, bits, width, height):
    kind = ROLES.get(role)
    if not kind or bits & ENABLED != ENABLED:
        return None
    left, top, w, h = map(int, call(obj, 'GetExtents', 'u', 1, interface=COMPONENT))
    if w < 3 or h < 3 or left + w // 2 < 0 or top + h // 2 < 0 or left + w // 2 >= width or top + h // 2 >= height:
        return None
    name = clean(prop(obj, 'Name'))
    if not name and kind not in ('textbox', 'combobox', 'spinbutton'):
        return None
    control = dict(id=identity(obj, role), role=kind, name=name, x=left, y=top, width=w, height=h)
    if kind in TOGGLES:
        control['state'] = bool(bits & CHECKED)
    elif kind == 'tab':
        control['state'] = bool(bits & SELECTED)
    if bits & FOCUSED:
        control['focused'] = True
    return control

def main(request):
    global bus
    address = dbus.SessionBus().call_blocking('org.a11y.Bus', '/org/a11y/bus', 'org.a11y.Bus', 'GetAddress', '', (), timeout=0.5)
    bus = dbus.bus.BusConnection(address)
    width, height = request['width'], request['height']
    win, role = find(request['pid'], request['title'], width, height)
    if not win:
        return dict(available=False)
    if request['op'] == 'press':
        for obj, kind, bits in walk(win):
            if identity(obj, kind) != request['id']:
                continue
            control = describe(obj, kind, bits, width, height)
            if not control or control['name'] != request['name']:
                return dict(available=True, pressed=False)
            for i in range(int(prop(obj, 'NActions', ACTION))):
                if str(call(obj, 'GetName', 'i', i, interface=ACTION)).casefold() in ('click', 'press', 'activate', 'toggle', 'jump'):
                    return dict(available=True, pressed=bool(call(obj, 'DoAction', 'i', i, interface=ACTION)))
            return dict(available=True, pressed=False)
        return dict(available=True, pressed=False)
    controls, labels, truncated = [], [], False
    try:
        for obj, kind, bits in walk(win):
            if kind == LABEL and role in DIALOGS:
                text = clean(prop(obj, 'Name'), 400)
                if text:
                    labels.append(text)
                continue
            control = describe(obj, kind, bits, width, height)
            if control:
                controls.append(control)
            if len(controls) >= 200:
                truncated = True
                break
    except TimeoutError:
        truncated = True
    return dict(available=True, dialog=role in DIALOGS, message=' '.join(labels)[:800], controls=controls, truncated=truncated)

print(json.dumps(main(json.load(sys.stdin))))
`;

function createControls({ env = process.env, exec = execFile } = {}) {
  function run(request, signal) {
    return new Promise((resolve, reject) => {
      const child = exec(
        "/usr/bin/python3",
        ["-I", "-B", "-c", helper],
        { env, timeout: 5000, killSignal: "SIGKILL", signal },
        (error, out) => {
          if (signal?.aborted) return reject(signal.reason);
          try {
            if (error) throw error;
            resolve(JSON.parse(out));
          } catch {
            // Missing bindings, no accessibility bus or an app that hangs.
            resolve({ available: false });
          }
        },
      );
      child.stdin.on("error", () => {});
      child.stdin.end(JSON.stringify(request));
    });
  }
  const about = ({ pid, title, frame }) => ({
    pid,
    title,
    width: frame.width,
    height: frame.height,
  });
  return {
    snapshot: (window, signal) =>
      run({ op: "snapshot", ...about(window) }, signal),
    press: (window, { id, name }, signal) =>
      run({ op: "press", id, name, ...about(window) }, signal),
  };
}

module.exports = { createControls };
