// Installed Linux applications, from their desktop entries. Entries are read
// as data: nothing in them goes through a shell.
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function entry(text) {
  const values = {};
  let inside = false;
  for (const line of text.split(/\r?\n/)) {
    if (line.startsWith("[")) {
      if (inside) break;
      inside = line.trim() === "[Desktop Entry]";
      continue;
    }
    const at = line.indexOf("=");
    if (!inside || at < 1 || line.startsWith("#")) continue;
    values[line.slice(0, at).trim()] ??= line.slice(at + 1).trim();
  }
  return values;
}

// The Exec key's own quoting, without its %f and %U placeholders.
function command(exec) {
  const words = [];
  let word = "",
    quoted = false,
    started = false;
  for (let i = 0; i < exec.length; i++) {
    const c = exec[i];
    if (quoted && c === "\\" && i + 1 < exec.length) word += exec[++i];
    else if (c === '"') {
      quoted = !quoted;
      started = true;
    } else if (!quoted && /\s/.test(c)) {
      if (started) words.push(word);
      word = "";
      started = false;
    } else if (!quoted && c === "%") {
      const code = exec[++i];
      if (code === "%") {
        word += "%";
        started = true;
      }
    } else {
      word += c;
      started = true;
    }
  }
  if (started) words.push(word);
  return words;
}

function applications(env = process.env, home = env.HOME || os.homedir()) {
  const roots = [
    env.XDG_DATA_HOME || path.join(home, ".local/share"),
    ...(env.XDG_DATA_DIRS || "/usr/local/share:/usr/share").split(":"),
    "/usr/share",
  ].filter((dir) => path.isAbsolute(dir));
  const found = new Map();
  for (const root of new Set(roots)) {
    const dir = path.join(root, "applications");
    let files = [];
    try {
      files = fs.readdirSync(dir, { recursive: true });
    } catch {}
    for (const file of files) {
      if (!file.endsWith(".desktop")) continue;
      const id = file.replaceAll("/", "-").slice(0, -8);
      if (found.has(id)) continue;
      let values;
      try {
        values = entry(fs.readFileSync(path.join(dir, file), "utf8"));
      } catch {
        continue;
      }
      // A hidden entry in a user's folder also hides the system's.
      found.set(
        id,
        values.Type === "Application" &&
          values.Hidden !== "true" &&
          values.NoDisplay !== "true" &&
          values.Exec
          ? {
              id,
              name: values.Name || id,
              description: values.GenericName || values.Comment || "",
              keywords: values.Keywords || "",
              command: command(values.Exec),
              terminal: values.Terminal === "true",
              windowClass: values.StartupWMClass || "",
            }
          : null,
      );
    }
  }
  return [...found.values()].filter((app) => app?.command.length);
}

const plain = (text) =>
  String(text)
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();

// Best match first. An empty result is better than a wrong application.
function search(apps, query) {
  const wanted = plain(query);
  if (!wanted) return [];
  const words = wanted.split(" ");
  const score = (app) => {
    const name = plain(app.name),
      id = plain(app.id),
      program = plain(path.basename(app.command[0] ?? ""));
    if (name === wanted || id === wanted) return 100;
    if (program === wanted) return 90;
    const tail = plain(app.id.split(".").at(-1));
    if (tail === wanted) return 85;
    if (name.startsWith(wanted + " ") || name.endsWith(" " + wanted)) return 70;
    if (words.every((w) => name.split(" ").includes(w))) return 60;
    const about = plain(app.description + " " + app.keywords).split(" ");
    if (words.every((w) => about.includes(w))) return 40;
    return 0;
  };
  return apps
    .map((app) => ({ app, score: score(app) }))
    .filter((match) => match.score)
    .sort((a, b) => b.score - a.score || a.app.name.length - b.app.name.length)
    .map((match) => match.app);
}

module.exports = { applications, search, command, entry };
