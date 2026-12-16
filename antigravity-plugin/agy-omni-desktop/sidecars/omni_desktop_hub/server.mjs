import { existsSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  createBridge,
  validateInspectParams,
  validateKeyframeParams,
  validateMacroName,
  validateMacroRunParams,
  validateRecordStartParams,
} from './bridge.mjs';
import { createSidecarHtml } from './ui.mjs';

function installEpipeGuard(proc = process) {
  const isEpipe = err => err?.code === 'EPIPE';
  for (const stream of [proc.stdout, proc.stderr]) {
    stream?.on?.('error', err => {
      if (!isEpipe(err)) throw err;
    });
  }
}

function startSelfReloadWatcher(directory, onChanged) {
  const pluginDirectory = resolve(directory, '../..');
  const snapshot = () => {
    try {
      const files = readdirSync(directory).filter(n => /\.(mjs|js|json)$/.test(n)).sort();
      return JSON.stringify([
        ...files.map(n => join(directory, n)),
        join(pluginDirectory, 'plugin.json'),
        join(pluginDirectory, 'mcp_config.json'),
      ].filter(f => existsSync(f)).map(f => {
        const st = statSync(f);
        return [f, st.mtimeMs, st.size];
      }));
    } catch {
      return null;
    }
  };
  let baseline = snapshot();
  let pendingSig = null;
  let pendingSince = 0;
  const timer = setInterval(() => {
    const current = snapshot();
    if (!current) return;
    if (!baseline) {
      baseline = current;
      return;
    }
    if (current !== baseline) {
      if (current !== pendingSig) {
        pendingSig = current;
        pendingSince = Date.now();
      } else if (Date.now() - pendingSince >= 1500) {
        clearInterval(timer);
        onChanged();
      }
    } else {
      pendingSig = null;
      pendingSince = 0;
    }
  }, 800);
  timer.unref?.();
  return () => clearInterval(timer);
}

export async function startServer({
  loadSdk = () => import('sidecar_sdk'),
  env = process.env,
  bridge = null,
} = {}) {
  // SidecarApp skips token validation when ANTIGRAVITY_SIDECAR_UI_TOKEN is absent.
  // Fail closed so the desktop inspector never listens unauthenticated.
  if (!env.ANTIGRAVITY_SIDECAR_UI_TOKEN?.trim()) {
    console.error('[agy-omni-desktop] sidecar UI disabled: missing ANTIGRAVITY_SIDECAR_UI_TOKEN');
    return null;
  }

  const { SidecarApp, Response } = await loadSdk();
  const app = new SidecarApp();
  const activeBridge = bridge || createBridge({ env });

  const registerPostOnly = (path, handler) => {
    app.api(path, () => new Response(JSON.stringify({ ok: false, error: 'method_not_allowed' }), {
      status: 405,
      contentType: 'application/json',
      headers: { Allow: 'POST' },
    }), 'GET');
    app.api(path, async data => {
      try {
        return await handler(data || {});
      } catch (err) {
        return { ok: false, error: err?.message || 'request_failed' };
      }
    }, 'POST');
  };

  app.page('/', () => createSidecarHtml());

  registerPostOnly('/api/health', () => activeBridge.health());
  registerPostOnly('/api/windows', () => activeBridge.windows());
  registerPostOnly('/api/inspect', data => activeBridge.inspect(validateInspectParams(data)));
  registerPostOnly('/api/macros', () => activeBridge.macros());
  registerPostOnly('/api/macro/run', data => activeBridge.macroRun(validateMacroRunParams(data)));
  registerPostOnly('/api/macro/delete', data => activeBridge.macroDelete(validateMacroName(data?.name)));
  registerPostOnly('/api/macro/compile', data => activeBridge.macroCompile(data));
  registerPostOnly('/api/hud', data => activeBridge.hudOverlay(data?.state));
  registerPostOnly('/api/policy/get', () => activeBridge.policyGet());
  registerPostOnly('/api/policy/set', data => activeBridge.policySet(data));
  registerPostOnly('/api/audit', data => activeBridge.audit(data?.limit));
  registerPostOnly('/api/record/start', data => activeBridge.recordStart(validateRecordStartParams(data)));
  registerPostOnly('/api/record/keyframe', data => activeBridge.recordKeyframe(validateKeyframeParams(data)));
  registerPostOnly('/api/record/stop', () => activeBridge.recordStop());
  registerPostOnly('/api/record/status', () => activeBridge.recordStatus());
  registerPostOnly('/api/recordings', () => activeBridge.recordings());
  registerPostOnly('/api/record/asset', data => activeBridge.readAsset(data?.path));
  registerPostOnly('/api/record/open-folder', data => activeBridge.openFolder(data?.path));
  registerPostOnly('/api/ghost-cursor', data => activeBridge.ghostCursor(data?.state));
  registerPostOnly('/api/media/doctor', () => activeBridge.mediaDoctor());

  await app.run();
  return app;
}

const isMain = Boolean(process.argv[1]) && fileURLToPath(import.meta.url) === resolve(process.argv[1]);
if (isMain) {
  installEpipeGuard();
  const app = await startServer();
  if (app) {
    const stopWatching = startSelfReloadWatcher(dirname(fileURLToPath(import.meta.url)), async () => {
      try { await app.close(); } catch {}
      process.exit(0);
    });
    const shutdown = async () => {
      stopWatching();
      try { await app.close(); } catch {}
      process.exit(0);
    };
    for (const sig of ['SIGTERM', 'SIGINT']) {
      process.once(sig, () => { void shutdown(); });
    }
  }
}
