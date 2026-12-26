// SPDX-License-Identifier: AGPL-3.0-only
// Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { authFetch } from "@/features/auth";

type ExecutionMode = "local" | "hybrid" | "cloud";

interface ExecutionPolicy {
  mode: ExecutionMode;
  maxConcurrentLocal: number;
  maxConcurrentCloud: number;
  autoDelegation: boolean;
  autoCloudFallback: boolean;
  mainBotId: string | null;
}

interface BotMember {
  id?: string;
  name?: string;
  role?: string;
  model?: string;
  instanceId?: string;
}

interface OpenMausBotStatus {
  running: boolean;
  attached: boolean;
  url: string;
  port: number;
  dataDir: string;
  version?: string | null;
  botsCount: number;
  bots: BotMember[];
  unslothProvider?: {
    configured: boolean;
    url?: string;
    managedModels?: string[];
  };
  policy?: ExecutionPolicy;
}

const MODE_LABELS: Record<ExecutionMode, string> = {
  local: "Local",
  hybrid: "Hybrid",
  cloud: "Cloud",
};

export function OpenMausBotPage() {
  const [status, setStatus] = useState<OpenMausBotStatus | null>(null);
  const [policy, setPolicy] = useState<ExecutionPolicy | null>(null);
  const [policyOpen, setPolicyOpen] = useState(false);
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadStatus = useCallback(async () => {
    try {
      const resp = await authFetch("/api/openmausbot/status");
      if (!resp.ok) {
        throw new Error(`Status check failed (${resp.status})`);
      }
      const data = (await resp.json()) as OpenMausBotStatus;
      setStatus(data);
      if (data.policy) setPolicy(data.policy);
      setError(null);
      return data;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reach OpenMausBot status endpoint.");
      return null;
    }
  }, []);

  const savePolicy = useCallback(async (patch: Partial<ExecutionPolicy>) => {
    setSavingPolicy(true);
    try {
      const resp = await authFetch("/api/openmausbot/policy", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!resp.ok) throw new Error(`Policy save failed (${resp.status})`);
      const updated = (await resp.json()) as ExecutionPolicy;
      setPolicy(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save execution policy.");
    } finally {
      setSavingPolicy(false);
    }
  }, []);

  const ensureRunning = useCallback(async () => {
    setStarting(true);
    setError(null);
    try {
      const resp = await authFetch("/api/openmausbot/start", {
        method: "POST",
      });
      if (!resp.ok) {
        throw new Error(`Start request failed (${resp.status})`);
      }
      const data = (await resp.json()) as { ok?: boolean; reason?: string };
      if (!data.ok) {
        throw new Error(data.reason || "OpenMausBot subsystem did not start.");
      }
      await loadStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start OpenMausBot subsystem.");
    } finally {
      setStarting(false);
    }
  }, [loadStatus]);

  useEffect(() => {
    let active = true;
    void (async () => {
      const current = await loadStatus();
      if (active && current && !current.running) {
        await ensureRunning();
      }
    })();
    return () => {
      active = false;
    };
  }, [loadStatus, ensureRunning]);

  if (status?.running) {
    const activeMainId = policy?.mainBotId ?? status.bots[0]?.id ?? null;
    return (
      <div className="flex h-full min-h-0 w-full flex-1 flex-col overflow-hidden bg-background">
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-border/60 bg-muted/20 px-4 py-1.5 text-xs">
          <div className="flex flex-wrap items-center gap-2 text-muted-foreground">
            <span className="font-medium text-foreground">Unified Agent System</span>
            <span>·</span>
            <span>
              {policy ? `${MODE_LABELS[policy.mode]} mode` : "Hybrid mode"} ·{" "}
              {policy?.maxConcurrentLocal ?? 1} local · {policy?.maxConcurrentCloud ?? 3} cloud
            </span>
            <span>·</span>
            <span>{status.botsCount} saved team agents</span>
            {status.unslothProvider?.configured ? (
              <>
                <span>·</span>
                <span className="text-emerald-600 dark:text-emerald-400">
                  Unsloth local engine linked
                </span>
              </>
            ) : null}
          </div>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant={policyOpen ? "secondary" : "ghost"}
              className="h-7 px-2.5 text-xs"
              onClick={() => setPolicyOpen((open) => !open)}
            >
              {policyOpen ? "Hide execution policy" : "Execution policy"}
            </Button>
          </div>
        </div>

        {policyOpen && policy ? (
          <div className="shrink-0 border-b border-border/60 bg-background px-4 py-3 text-xs">
            <div className="grid gap-4 md:grid-cols-3">
              <div className="space-y-2">
                <div className="font-medium text-foreground">Execution mode</div>
                <div className="flex gap-1.5">
                  {(["local", "hybrid", "cloud"] as const).map((mode) => (
                    <Button
                      key={mode}
                      size="sm"
                      variant={policy.mode === mode ? "default" : "outline"}
                      className="h-7 px-2.5 text-xs"
                      disabled={savingPolicy}
                      onClick={() => void savePolicy({ mode })}
                    >
                      {MODE_LABELS[mode]}
                    </Button>
                  ))}
                </div>
                <p className="text-muted-foreground">
                  Local serializes GPU inference; Hybrid keeps Main local and allows cloud subagents.
                </p>
              </div>

              <div className="space-y-2">
                <div className="font-medium text-foreground">Concurrency &amp; delegation</div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Max local inference</span>
                  <input
                    type="number"
                    min={1}
                    max={8}
                    value={policy.maxConcurrentLocal}
                    disabled={savingPolicy}
                    onChange={(e) =>
                      void savePolicy({ maxConcurrentLocal: Number(e.target.value) || 1 })
                    }
                    className="h-7 w-16 rounded border border-border bg-background px-2 text-right"
                  />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Max cloud requests</span>
                  <input
                    type="number"
                    min={1}
                    max={16}
                    value={policy.maxConcurrentCloud}
                    disabled={savingPolicy}
                    onChange={(e) =>
                      void savePolicy({ maxConcurrentCloud: Number(e.target.value) || 3 })
                    }
                    className="h-7 w-16 rounded border border-border bg-background px-2 text-right"
                  />
                </div>
                <label className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Automatic subagent delegation</span>
                  <input
                    type="checkbox"
                    checked={policy.autoDelegation}
                    disabled={savingPolicy}
                    onChange={(e) => void savePolicy({ autoDelegation: e.target.checked })}
                  />
                </label>
                <label className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Allow automatic cloud fallback</span>
                  <input
                    type="checkbox"
                    checked={policy.autoCloudFallback}
                    disabled={savingPolicy}
                    onChange={(e) => void savePolicy({ autoCloudFallback: e.target.checked })}
                  />
                </label>
              </div>

              <div className="space-y-2">
                <div className="font-medium text-foreground">Saved team (Main + On-demand)</div>
                <div className="flex max-h-28 flex-wrap gap-1.5 overflow-y-auto">
                  {status.bots.map((bot) => {
                    const isMain = bot.id === activeMainId;
                    return (
                      <button
                        key={bot.id || bot.name}
                        type="button"
                        disabled={savingPolicy || !bot.id}
                        onClick={() => bot.id && void savePolicy({ mainBotId: bot.id })}
                        className={`rounded-md border px-2 py-1 text-left transition ${
                          isMain
                            ? "border-primary bg-primary/10 text-foreground"
                            : "border-border bg-muted/30 text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        <span className="font-medium">{bot.name}</span>{" "}
                        <span className="opacity-75">
                          ({isMain ? "Main" : "On demand"})
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>
        ) : null}

        <iframe
          title="OpenMausBot Autonomous Agent System"
          src={status.url}
          className="h-full w-full flex-1 border-0"
          allow="clipboard-read; clipboard-write; microphone; camera; fullscreen"
        />
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-4 p-8 text-center">
      <div className="space-y-1.5">
        <h1 className="text-lg font-semibold">OpenMausBot Agent System</h1>
        <p className="text-sm text-muted-foreground">
          {starting
            ? "Starting integrated OpenMausBot runtime with your saved team..."
            : error || "Connecting to OpenMausBot agent subsystem..."}
        </p>
        {status ? (
          <p className="text-xs text-muted-foreground">
            Saved team: {status.botsCount} bots · Data: {status.dataDir}
          </p>
        ) : null}
      </div>
      {!starting ? (
        <Button onClick={() => void ensureRunning()}>
          Start OpenMausBot Subsystem
        </Button>
      ) : null}
    </div>
  );
}
