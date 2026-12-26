// SPDX-License-Identifier: AGPL-3.0-only
// Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

/**
 * Lightweight offline spell-check settings cache and safe autocorrect helper for the
 * chat composer. Relies on the OS/WebKitGTK Enchant+Hunspell engine for real-time
 * underlines and right-click suggestions (zero LLM tokens / cloud credits).
 */

export interface SpellcheckSettings {
  enabled: boolean;
  autocorrect: boolean;
  language: string;
  custom_words: string[];
}

const DEFAULT_SETTINGS: SpellcheckSettings = {
  enabled: true,
  autocorrect: true,
  language: "en_US",
  custom_words: [],
};

// Safe, unambiguous high-frequency English typos only. Never modifies code/paths/URLs/flags.
const SAFE_TYPOS: Record<string, string> = {
  teh: "the",
  adn: "and",
  taht: "that",
  hte: "the",
  waht: "what",
  wher: "where",
  wiht: "with",
  jsut: "just",
  becuase: "because",
  beacuse: "because",
  recieve: "receive",
  seperate: "separate",
  definately: "definitely",
  definitly: "definitely",
  occured: "occurred",
  occurence: "occurrence",
  untill: "until",
  thier: "their",
  wont: "won't",
  cant: "can't",
  doesnt: "doesn't",
  dont: "don't",
  didnt: "didn't",
  isnt: "isn't",
  arent: "aren't",
  wouldnt: "wouldn't",
  couldnt: "couldn't",
  shouldnt: "shouldn't",
  wierd: "weird",
  acheive: "achieve",
  beleive: "believe",
  calender: "calendar",
  commited: "committed",
  concieve: "conceive",
  enviroment: "environment",
  enviornment: "environment",
  excercise: "exercise",
  familar: "familiar",
  futher: "further",
  goverment: "government",
  immediatly: "immediately",
  independant: "independent",
  intial: "initial",
  knwo: "know",
  lenght: "length",
  mispelled: "misspelled",
  neccessary: "necessary",
  noticable: "noticeable",
  persistant: "persistent",
  prefered: "preferred",
  proccess: "process",
  proffesional: "professional",
  reccomend: "recommend",
  refered: "referred",
  realy: "really",
  responsiblity: "responsibility",
  runing: "running",
  scedule: "schedule",
  succesful: "successful",
  suprise: "surprise",
  theres: "there's",
  togehter: "together",
  tommorow: "tomorrow",
  tyep: "type",
  usally: "usually",
  verison: "version",
  wether: "whether",
  writting: "writing",
  yuor: "your",
};

const BUILTIN_PROTECTED = new Set([
  "unsloth", "sterling", "knox", "roman", "jade", "bishop", "sloane", "maya", "ledger",
  "koda", "opencode", "antigravity", "openmausbot", "qwen", "qwen3", "qwen4", "llama",
  "gguf", "lora", "qlora", "cuda", "rocm", "vram", "mcp", "tauri", "webkit", "hunspell",
]);

let cachedSettings: SpellcheckSettings = { ...DEFAULT_SETTINGS };
let fetchPromise: Promise<SpellcheckSettings> | null = null;

export function getCachedSpellcheckSettings(): SpellcheckSettings {
  return cachedSettings;
}

export function invalidateSpellcheckCache(): void {
  fetchPromise = null;
  void loadSpellcheckSettings();
}

export async function loadSpellcheckSettings(): Promise<SpellcheckSettings> {
  if (fetchPromise) return fetchPromise;
  fetchPromise = fetch("/api/spellcheck/settings", { credentials: "same-origin" })
    .then(async (resp) => {
      if (!resp.ok) return cachedSettings;
      const data = await resp.json();
      cachedSettings = {
        enabled: data.enabled !== false,
        autocorrect: data.autocorrect !== false,
        language: typeof data.language === "string" ? data.language : "en_US",
        custom_words: Array.isArray(data.custom_words) ? data.custom_words : [],
      };
      return cachedSettings;
    })
    .catch(() => cachedSettings)
    .finally(() => {
      fetchPromise = null;
    });
  return fetchPromise;
}

function isInsideProtectedSpan(text: string, cursor: number): boolean {
  const before = text.slice(0, cursor);
  // Odd number of fenced code markers ``` means cursor is inside a code block.
  const fences = before.match(/```/g);
  if (fences && fences.length % 2 === 1) return true;
  // Odd number of backticks on current line means cursor is inside inline code.
  const lineStart = before.lastIndexOf("\n") + 1;
  const lineBefore = before.slice(lineStart);
  const ticks = lineBefore.match(/`/g);
  if (ticks && ticks.length % 2 === 1) return true;
  // Check token immediately preceding the cursor for URL/path/flag/env var.
  const tokenMatch = lineBefore.match(/(\S+)$/);
  if (!tokenMatch) return false;
  const token = tokenMatch[1];
  if (
    /^https?:\/\//i.test(token) ||
    /^file:\/\//i.test(token) ||
    /^[~.]?\/[\w./\-+]*$/.test(token) ||
    /^[A-Za-z]:\\/.test(token) ||
    token.startsWith("$") ||
    token.startsWith("-") ||
    token.includes("_") ||
    token.includes("::")
  ) {
    return true;
  }
  return false;
}

function preserveCase(original: string, replacement: string): string {
  if (original === original.toUpperCase() && original.length > 1) {
    return replacement.toUpperCase();
  }
  if (original[0] === original[0].toUpperCase()) {
    return replacement[0].toUpperCase() + replacement.slice(1);
  }
  return replacement;
}

/**
 * Attempt a single safe autocorrect on the word just completed by Space or punctuation.
 * Preserves cursor position and uses setRangeText so undo/redo stays intact.
 */
export function maybeAutocorrectLastWord(
  el: HTMLTextAreaElement,
  settings: SpellcheckSettings = cachedSettings,
): boolean {
  if (!settings.enabled || !settings.autocorrect) return false;
  const cursor = el.selectionStart;
  if (cursor === null || cursor !== el.selectionEnd || cursor < 2) return false;
  const text = el.value;
  if (isInsideProtectedSpan(text, cursor)) return false;

  const before = text.slice(0, cursor);
  const match = before.match(/([A-Za-z]+)$/);
  if (!match) return false;
  const word = match[1];
  const low = word.toLowerCase();
  if (BUILTIN_PROTECTED.has(low)) return false;
  if (settings.custom_words.some((w) => w.toLowerCase() === low)) return false;

  const replacement = SAFE_TYPOS[low];
  if (!replacement) return false;
  const cased = preserveCase(word, replacement);
  if (cased === word) return false;

  const start = cursor - word.length;
  el.setRangeText(cased, start, cursor, "end");
  el.dispatchEvent(new Event("input", { bubbles: true }));
  return true;
}
