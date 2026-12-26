#!/usr/bin/env node
/**
 * Standalone HTTP MCP + TRUE LIVE MJPEG Computer View server for Unsloth Studio.
 *
 * Unsloth's own MIT-derived Computer Use subsystem (vendored from Strata, no runtime dependency):
 *   - POST /mcp          : Streamable HTTP JSON-RPC 2.0 MCP (all 29 cu_* tools)
 *   - GET  /stream.mjpeg : True continuous MJPEG desktop stream (adaptive, zero LLM token spam)
 *   - GET  /live         : Minimal live viewer + Pause/Resume/Take Over/Cancel controls
 *   - GET  /status       : JSON status (desktop caps, Unity monitor, active errors)
 *   - GET  /events       : Cached compiler/Unity/runtime events
 *   - POST /control      : pause | resume | takeover | release | cancel
 *   - GET  /health       : Liveness check
 */

import { execFile } from 'node:child_process';
import { createServer } from 'node:http';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { ComputerUseService } from './service.mjs';
import { COMPUTER_USE_TOOLS, executeComputerUseTool } from './tools.mjs';

const execFileAsync = promisify(execFile);
const PORT = Number(process.env.UNSLOTH_CU_PORT || 28290);
const HOST = '127.0.0.1';
const DATA_DIR = join(homedir(), '.unsloth', 'studio', 'computer-use');

const computerUse = new ComputerUseService({ dataDir: DATA_DIR });
computerUse.monitor.start();

// Shared JPEG frame broadcaster so multiple live viewers share ONE capture pipeline.
const streamClients = new Set();
let streamTimer = null;
let streamInFlight = false;

async function grabJpegFrame(maxWidth = 1280, quality = 65) {
  const out = await executeComputerUseTool(computerUse, 'cu_capture_screen', { maxWidth }, { actor: 'LiveView' });
  const b64 = out?.image?.data;
  if (!b64) throw new Error('No image bytes returned by cu_capture_screen');
  const pngBuf = Buffer.from(b64, 'base64');
  if (out.image.mimeType === 'image/jpeg') return pngBuf;
  const script = [
    'import io, sys',
    'from PIL import Image',
    'q = int(sys.argv[1])',
    'im = Image.open(io.BytesIO(sys.stdin.buffer.read())).convert("RGB")',
    'im.save(sys.stdout.buffer, format="JPEG", quality=q)',
  ].join('\n');
  return new Promise((resolve, reject) => {
    const child = execFile('python3', ['-c', script, String(quality)], { encoding: 'buffer', maxBuffer: 8 * 1024 * 1024, timeout: 4000 }, (err, stdout) => {
      if (err) reject(err);
      else resolve(stdout);
    });
    child.stdin.end(pngBuf);
  });
}

function ensureStreamLoop() {
  if (streamTimer || streamClients.size === 0) return;
  const tick = async () => {
    if (streamClients.size === 0) {
      clearInterval(streamTimer);
      streamTimer = null;
      return;
    }
    if (streamInFlight || computerUse.paused) return;
    streamInFlight = true;
    try {
      const jpeg = await grabJpegFrame(Number(computerUse.settings.maxWidth) || 1280, 62);
      const header = Buffer.from(
        `--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${jpeg.length}\r\n\r\n`,
      );
      const trailer = Buffer.from('\r\n');
      for (const res of [...streamClients]) {
        try {
          res.write(header);
          res.write(jpeg);
          res.write(trailer);
        } catch {
          streamClients.delete(res);
        }
      }
    } catch (e) { console.error('[mjpeg]', e.message); }
    finally { streamInFlight = false; }
  };
  void tick();
  streamTimer = setInterval(() => { void tick(); }, Number(process.env.UNSLOTH_CU_FRAME_MS || 350));
}

function json(res, status, data) {
  const body = JSON.stringify(data);
  res.writeHead(status, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body) });
  res.end(body);
}

async function readJson(req) {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  if (!chunks.length) return {};
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

const LIVE_HTML = `<!doctype html>
<html>
<head>
<meta charset="utf-8"><title>Live Computer View — Unsloth</title>
<style>
  body { margin: 0; background: #0f1117; color: #e5e7eb; font-family: system-ui, sans-serif; display: flex; flex-direction: column; height: 100vh; }
  header { display: flex; align-items: center; gap: 8px; padding: 8px 14px; background: #161922; border-bottom: 1px solid #2b3040; font-size: 13px; }
  button { background: #262b3a; color: #f3f4f6; border: 1px solid #3a4156; border-radius: 6px; padding: 4px 10px; cursor: pointer; font-size: 12px; }
  button.danger { background: #991b1b; border-color: #b91c1c; }
  main { flex: 1; display: flex; align-items: center; justify-content: center; overflow: hidden; padding: 8px; }
  img { max-width: 100%; max-height: 100%; object-fit: contain; border-radius: 6px; border: 1px solid #2b3040; }
  #st { margin-left: auto; opacity: 0.78; font-size: 12px; }
</style>
</head>
<body>
<header>
  <strong>Live Computer View</strong>
  <button onclick="ctl('pause')">Pause</button>
  <button onclick="ctl('resume')">Resume</button>
  <button class="danger" onclick="ctl('takeover')">Take Over</button>
  <button onclick="ctl('release')">Release</button>
  <button onclick="ctl('cancel')">Cancel Inputs</button>
  <span id="st">connecting…</span>
</header>
<main><img src="/stream.mjpeg" alt="Live desktop stream"></main>
<script>
async function ctl(action) {
  await fetch('/control', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ action }) });
  poll();
}
async function poll() {
  try {
    const r = await fetch('/status');
    const d = await r.json();
    const s = d.status;
    document.getElementById('st').textContent =
      s.capabilities.desktop + ' · ' +
      (s.userTakeover ? 'USER TAKEOVER' : s.paused ? 'PAUSED' : 'LIVE') +
      ' · Unity: ' + (s.monitor.unity.running ? (s.monitor.unity.compiling ? 'Compiling' : 'Running') : 'Idle') +
      ' · Errors: ' + s.monitor.errorCount;
  } catch {}
}
poll(); setInterval(poll, 3000);
</script>
</body>
</html>`;

const server = createServer(async (req, res) => {
  const url = new URL(req.url || '/', `http://${HOST}:${PORT}`);
  const path = url.pathname;
  const method = req.method || 'GET';

  if (path === '/health' && method === 'GET') {
    return json(res, 200, { ok: true, tools: COMPUTER_USE_TOOLS.length, liveClients: streamClients.size });
  }

  if (path === '/live' && method === 'GET') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(LIVE_HTML);
    return;
  }

  if (path === '/stream.mjpeg' && method === 'GET') {
    res.writeHead(200, {
      'content-type': 'multipart/x-mixed-replace; boundary=frame',
      'cache-control': 'no-store, no-cache, must-revalidate',
      'connection': 'keep-alive',
    });
    streamClients.add(res);
    ensureStreamLoop();
    req.on('close', () => { streamClients.delete(res); });
    return;
  }

  if (path === '/status' && method === 'GET') {
    return json(res, 200, { status: computerUse.getStatus(), timeline: computerUse.timeline.slice(-40) });
  }

  if (path === '/events' && method === 'GET') {
    void computerUse.monitor.poll().catch(() => {});
    return json(res, 200, {
      unity: computerUse.monitor.unity,
      events: computerUse.monitor.getEvents({ severity: url.searchParams.get('severity') || null, limit: 60 }),
    });
  }

  if (path === '/control' && method === 'POST') {
    try {
      const body = await readJson(req);
      const action = String(body.action || '');
      if (action === 'pause') computerUse.setPaused(true);
      else if (action === 'resume') computerUse.setPaused(false);
      else if (action === 'takeover') computerUse.takeover();
      else if (action === 'release') computerUse.releaseTakeover();
      else if (action === 'cancel') computerUse.desktop.cancelAll();
      return json(res, 200, { status: computerUse.getStatus() });
    } catch (e) {
      return json(res, 400, { error: e.message });
    }
  }

  if (path === '/mcp' && method === 'POST') {
    let body;
    try { body = await readJson(req); } catch { return json(res, 400, { jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Invalid JSON' } }); }
    const { id, method: rpcMethod, params } = body || {};
    if (rpcMethod === 'notifications/initialized' || id === undefined || id === null) {
      res.writeHead(202);
      res.end();
      return;
    }
    try {
      if (rpcMethod === 'initialize') {
        return json(res, 200, {
          jsonrpc: '2.0', id,
          result: {
            protocolVersion: '2024-11-05',
            capabilities: { tools: {} },
            serverInfo: { name: 'unsloth-computer-use', version: '1.0.0' },
          },
        });
      }
      if (rpcMethod === 'tools/list') {
        return json(res, 200, {
          jsonrpc: '2.0', id,
          result: {
            tools: COMPUTER_USE_TOOLS.map(t => ({
              name: t.name, description: t.description, inputSchema: t.parameters,
            })),
          },
        });
      }
      if (rpcMethod === 'tools/call') {
        const name = params?.name;
        const args = params?.arguments ?? {};
        try {
          const out = await executeComputerUseTool(computerUse, name, args, { actor: 'Sterling' });
          const content = [{ type: 'text', text: String(out.text ?? 'Done.') }];
          if (out.image?.data && out.image?.mimeType) {
            content.push({ type: 'image', data: out.image.data, mimeType: out.image.mimeType });
          }
          return json(res, 200, { jsonrpc: '2.0', id, result: { content } });
        } catch (err) {
          return json(res, 200, {
            jsonrpc: '2.0', id,
            result: { isError: true, content: [{ type: 'text', text: String(err?.message ?? err) }] },
          });
        }
      }
      return json(res, 200, { jsonrpc: '2.0', id, error: { code: -32601, message: `Method not found: ${rpcMethod}` } });
    } catch (err) {
      return json(res, 500, { jsonrpc: '2.0', id, error: { code: -32000, message: String(err?.message ?? err) } });
    }
  }

  return json(res, 404, { error: 'Not found' });
});

function shutdown() {
  if (streamTimer) clearInterval(streamTimer);
  computerUse.close();
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 1500).unref();
}
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);

server.listen(PORT, HOST, () => {
  console.log(`[unsloth-computer-use] MCP=http://${HOST}:${PORT}/mcp  LIVE=http://${HOST}:${PORT}/live  tools=${COMPUTER_USE_TOOLS.length}`);
});
