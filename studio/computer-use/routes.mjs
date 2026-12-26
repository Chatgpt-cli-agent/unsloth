/**
 * HTTP API routes for Unsloth's native Computer Use & Live Error Monitoring.
 */

import { timingSafeEqual } from 'node:crypto';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { executeComputerUseTool } from './tools.mjs';

function sameSecret(a, b) {
  const ba = Buffer.from(String(a ?? ''));
  const bb = Buffer.from(String(b ?? ''));
  return ba.length > 0 && ba.length === bb.length && timingSafeEqual(ba, bb);
}

export function createComputerUseRoutes({ computerUse, token, json, error, readBody, onChange = () => {}, stopTurn = null }) {
  return async function handleComputerUseRoute(req, res, path, method, url) {
    if (path === '/api/computer-use/call' && method === 'POST') {
      const auth = String(req.headers?.authorization ?? '');
      const supplied = auth.startsWith('Bearer ') ? auth.slice(7).trim() : '';
      if (!sameSecret(supplied, token)) return error(res, 401, 'Unauthorized computer-use call.');
      // The harness gave up on the call (Stop, or its own limit): so does the desktop.
      const gone = new AbortController();
      res.once?.('close', () => { if (!res.writableEnded) gone.abort(new Error('The call was cancelled.')); });
      try {
        const body = await readBody(req);
        const out = await executeComputerUseTool(computerUse, body.name, body.args ?? {}, { signal: gone.signal });
        json(res, 200, { text: out.text, image: out.image || null, isError: Boolean(out.isError) });
      } catch (e) {
        error(res, 400, e.message);
      }
      return true;
    }

    if (path === '/api/computer-use/status' && method === 'GET') {
      json(res, 200, { status: computerUse.getStatus(), timeline: computerUse.timeline.slice(-40) });
      return true;
    }

    if (path === '/api/computer-use/displays' && method === 'GET') {
      try {
        json(res, 200, { displays: await computerUse.desktop.listDisplays() });
      } catch (e) { error(res, 500, e.message); }
      return true;
    }

    if (path === '/api/computer-use/windows' && method === 'GET') {
      try {
        json(res, 200, {
          windows: await computerUse.desktop.listWindows(),
          active: await computerUse.desktop.engine?.activeWindow().catch(() => null) ?? null,
        });
      } catch (e) { error(res, 500, e.message); }
      return true;
    }

    if (path === '/api/computer-use/events' && method === 'GET') {
      // Return cached events immediately without blocking request handling; refresh in background if stale.
      void computerUse.monitor.poll().catch(() => {});
      const severity = url.searchParams.get('severity') || null;
      const limit = Number(url.searchParams.get('limit') || 60);
      json(res, 200, {
        unity: computerUse.monitor.unity,
        events: computerUse.monitor.getEvents({ severity, limit }),
      });
      return true;
    }

    if (path === '/api/computer-use/settings' && method === 'PUT') {
      try {
        const body = await readBody(req);
        const settings = computerUse.saveSettings(body);
        onChange('computer-use');
        json(res, 200, { settings });
      } catch (e) { error(res, 400, e.message); }
      return true;
    }

    if (path === '/api/computer-use/control' && method === 'POST') {
      try {
        const body = await readBody(req);
        const action = String(body.action || '');
        if (action === 'start' || action === 'opensky_start') computerUse.startLive();
        else if (action === 'stop' || action === 'opensky_stop') {
          // Stop means the assistant, not only the preview. Its desktop input ends here and now; the turn ends right after.
          const { task } = computerUse.getStatus();
          computerUse.cancelAll();
          computerUse.stopLive();
          if (task?.chatId) void Promise.resolve(stopTurn?.(task.chatId)).catch(() => {});
        }
        else if (action === 'pause' || action === 'opensky_pause') computerUse.setPaused(true);
        else if (action === 'resume' || action === 'opensky_resume') computerUse.setPaused(false);
        else if (action === 'takeover') computerUse.takeover();
        else if (action === 'release') computerUse.releaseTakeover();
        else if (action === 'cancel') computerUse.cancelAll();
        else if (action === 'capture') {
          const { obs } = await computerUse.desktop.look({ display: body.display || undefined }, { maxSide: Number(computerUse.settings.maxWidth) || 1280 });
          computerUse.latestObsId = obs.id;
        } else {
          return error(res, 400, `Unknown control action: ${action}`);
        }
        onChange('computer-use');
        json(res, 200, { status: computerUse.getStatus(), timeline: computerUse.timeline.slice(-40) });
      } catch (e) { error(res, 400, e.message); }
      return true;
    }

    if (path === '/api/computer-use/save-to-library' && method === 'POST') {
      try {
        const body = await readBody(req);
        const obsId = body.observationId || computerUse.latestObsId;
        const item = await computerUse.saveObservationToLibrary(obsId, {
          name: body.name || null,
          projectId: body.projectId || null,
          chatId: body.chatId || null,
        });
        json(res, 201, { item });
      } catch (e) { error(res, 400, e.message); }
      return true;
    }

    const frameMatch = /^\/api\/computer-use\/frame\/([^/]+)$/.exec(path);
    if (frameMatch && method === 'GET') {
      const obs = computerUse.desktop.getObservation(decodeURIComponent(frameMatch[1]));
      if (!obs || !existsSync(obs.path)) return error(res, 404, 'Observation frame not found.');
      const buf = await readFile(obs.path);
      res.writeHead(200, {
        'content-type': obs.mimeType || 'image/png',
        'content-length': buf.length,
        'cache-control': 'private, max-age=300, immutable',
      });
      res.end(buf);
      return true;
    }

    return false;
  };
}
