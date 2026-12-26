// SPDX-License-Identifier: AGPL-3.0-only
// Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Switch } from "@/components/ui/switch";
import {
  invalidateSpellcheckCache,
  loadSpellcheckSettings,
  type SpellcheckSettings,
} from "@/features/chat/utils/spellcheck";

interface NativeAgent {
  id: string;
  name: string;
  role: string;
  description: string;
  instructions: string;
  enabled: boolean;
  is_default: boolean;
  is_subagent: boolean;
  color: string;
  model_override: string | null;
  provider_override: string | null;
  skills: string[];
  memory_enabled: boolean;
}

export function NativeAgentsSettingsSection() {
  const [agents, setAgents] = useState<NativeAgent[]>([]);
  const [defaultId, setDefaultId] = useState<string>("sterling");
  const [editing, setEditing] = useState<NativeAgent | null>(null);
  const [newName, setNewName] = useState("");
  const [newRole, setNewRole] = useState("");
  const [status, setStatus] = useState<string>("");

  const refresh = useCallback(async () => {
    try {
      const resp = await fetch("/api/agents/", { credentials: "same-origin" });
      if (!resp.ok) return;
      const data = await resp.json();
      setAgents(Array.isArray(data.agents) ? data.agents : []);
      if (typeof data.default_agent_id === "string") setDefaultId(data.default_agent_id);
    } catch {
      // Fail softly when backend is offline.
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleSetDefault = async (agentId: string) => {
    const resp = await fetch("/api/agents/default", {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agent_id: agentId }),
    });
    if (resp.ok) {
      setStatus(`Default agent set to ${agentId}.`);
      await refresh();
    }
  };

  const handleSave = async (agent: NativeAgent) => {
    const resp = await fetch(`/api/agents/${encodeURIComponent(agent.id)}`, {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(agent),
    });
    if (resp.ok) {
      setStatus(`Saved ${agent.name}.`);
      setEditing(null);
      await refresh();
    }
  };

  const handleDelete = async (agentId: string) => {
    const resp = await fetch(`/api/agents/${encodeURIComponent(agentId)}`, {
      method: "DELETE",
      credentials: "same-origin",
    });
    if (resp.ok) {
      setStatus(`Removed ${agentId}.`);
      if (editing?.id === agentId) setEditing(null);
      await refresh();
    }
  };

  const handleCreate = async () => {
    const name = newName.trim();
    if (!name) return;
    const resp = await fetch("/api/agents/", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        role: newRole.trim() || "Specialist Subagent",
        description: "",
        instructions: `You are ${name}, a specialist subagent reporting to Sterling.`,
        enabled: true,
        is_default: false,
        is_subagent: true,
      }),
    });
    if (resp.ok) {
      setNewName("");
      setNewRole("");
      setStatus(`Created ${name}.`);
      await refresh();
    }
  };

  return (
    <div className="space-y-3 rounded-lg border border-border p-4">
      <div>
        <h3 className="text-sm font-semibold text-foreground">
          Native Agents &amp; Subagents
        </h3>
        <p className="text-xs text-muted-foreground">
          One native team inside Unsloth sharing the active model by default (no external OpenMausBot dependency).
          New conversations start with the default agent.
        </p>
      </div>

      {status ? <p className="text-xs text-muted-foreground">{status}</p> : null}

      <div className="space-y-2">
        {agents.map((agent) => (
          <div
            key={agent.id}
            className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/70 px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="text-sm font-medium text-foreground">{agent.name}</span>
                {agent.id === defaultId ? (
                  <span className="rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-medium text-primary">
                    Default
                  </span>
                ) : (
                  <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                    Subagent
                  </span>
                )}
                <span className="text-[11px] text-muted-foreground">
                  {agent.model_override ? `Model: ${agent.model_override}` : "Shared active model"}
                </span>
              </div>
              <p className="truncate text-xs text-muted-foreground">{agent.role}</p>
            </div>
            <div className="flex items-center gap-2">
              {agent.id !== defaultId ? (
                <Button size="sm" variant="outline" onClick={() => void handleSetDefault(agent.id)}>
                  Make default
                </Button>
              ) : null}
              <Button size="sm" variant="outline" onClick={() => setEditing({ ...agent })}>
                Edit
              </Button>
              {agent.id !== defaultId ? (
                <Button size="sm" variant="ghost" onClick={() => void handleDelete(agent.id)}>
                  Remove
                </Button>
              ) : null}
            </div>
          </div>
        ))}
      </div>

      {editing ? (
        <div className="space-y-2 rounded-md border border-border bg-muted/30 p-3">
          <div className="text-xs font-semibold">Edit {editing.name}</div>
          <div className="grid gap-2 sm:grid-cols-2">
            <Input
              value={editing.name}
              onChange={(e) => setEditing({ ...editing, name: e.target.value })}
              placeholder="Name"
            />
            <Input
              value={editing.role}
              onChange={(e) => setEditing({ ...editing, role: e.target.value })}
              placeholder="Role"
            />
          </div>
          <Input
            value={editing.model_override ?? ""}
            onChange={(e) =>
              setEditing({ ...editing, model_override: e.target.value.trim() || null })
            }
            placeholder="Optional model override (leave blank to share active model)"
          />
          <Textarea
            rows={4}
            value={editing.instructions}
            onChange={(e) => setEditing({ ...editing, instructions: e.target.value })}
            placeholder="System instructions / persona"
          />
          <div className="flex items-center justify-between">
            <label className="flex items-center gap-2 text-xs">
              <Switch
                checked={editing.enabled}
                onCheckedChange={(checked) => setEditing({ ...editing, enabled: checked })}
              />
              Enabled
            </label>
            <div className="flex gap-2">
              <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>
                Cancel
              </Button>
              <Button size="sm" onClick={() => void handleSave(editing)}>
                Save
              </Button>
            </div>
          </div>
        </div>
      ) : null}

      <div className="flex flex-wrap gap-2 border-t border-border/60 pt-3">
        <Input
          className="max-w-[180px]"
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          placeholder="New agent name"
        />
        <Input
          className="min-w-[200px] flex-1"
          value={newRole}
          onChange={(e) => setNewRole(e.target.value)}
          placeholder="Specialist role"
        />
        <Button size="sm" variant="outline" onClick={() => void handleCreate()}>
          Add agent
        </Button>
      </div>
    </div>
  );
}

export function SpellcheckSettingsSection() {
  const [settings, setSettings] = useState<SpellcheckSettings>({
    enabled: true,
    autocorrect: true,
    language: "en_US",
    custom_words: [],
  });
  const [engine, setEngine] = useState<string>("hunspell");
  const [newWord, setNewWord] = useState("");

  useEffect(() => {
    void loadSpellcheckSettings().then((s) => setSettings(s));
    void fetch("/api/spellcheck/settings", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d?.engine) setEngine(String(d.engine));
      })
      .catch(() => {});
  }, []);

  const update = async (patch: Partial<SpellcheckSettings>) => {
    const resp = await fetch("/api/spellcheck/settings", {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    if (resp.ok) {
      const data = await resp.json();
      setSettings({
        enabled: data.enabled !== false,
        autocorrect: data.autocorrect !== false,
        language: data.language || "en_US",
        custom_words: Array.isArray(data.custom_words) ? data.custom_words : [],
      });
      invalidateSpellcheckCache();
    }
  };

  const addWord = async () => {
    const word = newWord.trim();
    if (!word) return;
    const resp = await fetch("/api/spellcheck/dictionary", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ word }),
    });
    if (resp.ok) {
      const data = await resp.json();
      setSettings((prev) => ({
        ...prev,
        custom_words: Array.isArray(data.custom_words) ? data.custom_words : prev.custom_words,
      }));
      setNewWord("");
      invalidateSpellcheckCache();
    }
  };

  const removeWord = async (word: string) => {
    const resp = await fetch(`/api/spellcheck/dictionary/${encodeURIComponent(word)}`, {
      method: "DELETE",
      credentials: "same-origin",
    });
    if (resp.ok) {
      const data = await resp.json();
      setSettings((prev) => ({
        ...prev,
        custom_words: Array.isArray(data.custom_words) ? data.custom_words : prev.custom_words,
      }));
      invalidateSpellcheckCache();
    }
  };

  return (
    <div className="space-y-3 rounded-lg border border-border p-4">
      <div>
        <h3 className="text-sm font-semibold text-foreground">
          Spell-Check &amp; Autocorrect (Offline)
        </h3>
        <p className="text-xs text-muted-foreground">
          Local engine: <code>{engine}</code>. Uses zero AI tokens and protects code, paths, URLs, flags, model names, and agent names.
        </p>
      </div>
      <div className="flex items-center justify-between">
        <span className="text-sm">Real-time spell-check underlines &amp; suggestions</span>
        <Switch
          checked={settings.enabled}
          onCheckedChange={(checked) => void update({ enabled: checked })}
        />
      </div>
      <div className="flex items-center justify-between">
        <span className="text-sm">Automatic typo correction on word boundary</span>
        <Switch
          checked={settings.autocorrect}
          onCheckedChange={(checked) => void update({ autocorrect: checked })}
        />
      </div>
      <div className="space-y-2 border-t border-border/60 pt-2">
        <div className="text-xs font-medium text-muted-foreground">Personal dictionary</div>
        <div className="flex gap-2">
          <Input
            value={newWord}
            onChange={(e) => setNewWord(e.target.value)}
            placeholder="Add custom word (e.g. project term)"
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void addWord();
              }
            }}
          />
          <Button size="sm" variant="outline" onClick={() => void addWord()}>
            Add
          </Button>
        </div>
        {settings.custom_words.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {settings.custom_words.map((word) => (
              <button
                key={word}
                type="button"
                className="rounded border border-border px-2 py-0.5 text-xs hover:bg-muted"
                onClick={() => void removeWord(word)}
                title="Click to remove"
              >
                {word} ×
              </button>
            ))}
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">No custom words added yet.</p>
        )}
      </div>
    </div>
  );
}
