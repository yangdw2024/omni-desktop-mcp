import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  listMacros,
  readAuditLog,
  readRecordingAssetDataUri,
  resolvePythonSpec,
  runBridgeCommand,
  validateInspectParams,
  validateKeyframeParams,
  validateMacroName,
  validateMacroRunParams,
  validateRecordStartParams,
} from '../agy-omni-desktop/sidecars/omni_desktop_hub/bridge.mjs';
import { startServer } from '../agy-omni-desktop/sidecars/omni_desktop_hub/server.mjs';
import { createSidecarHtml } from '../agy-omni-desktop/sidecars/omni_desktop_hub/ui.mjs';

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const PLUGIN_DIR = join(REPO_ROOT, 'antigravity-plugin', 'agy-omni-desktop');
const SDK_CANDIDATES = [
  join(process.env.USERPROFILE || '', '.gemini', 'antigravity', 'lib', 'node_modules', 'sidecar_sdk', 'index.mjs'),
  join(process.env.HOME || '', '.gemini', 'antigravity', 'lib', 'node_modules', 'sidecar_sdk', 'index.mjs'),
];
const REAL_SDK_PATH = SDK_CANDIDATES.find(p => p && existsSync(p));

test('Antigravity plugin manifests and skill frontmatter are valid and version-synced', () => {
  const pkg = JSON.parse(readFileSync(join(REPO_ROOT, 'package.json'), 'utf8'));
  const plugin = JSON.parse(readFileSync(join(PLUGIN_DIR, 'plugin.json'), 'utf8'));
  const sidecar = JSON.parse(readFileSync(join(PLUGIN_DIR, 'sidecars', 'omni_desktop_hub', 'sidecar.json'), 'utf8'));
  const mcp = JSON.parse(readFileSync(join(PLUGIN_DIR, 'mcp_config.json'), 'utf8'));
  const skill = readFileSync(join(PLUGIN_DIR, 'skills', 'omni-desktop-control', 'SKILL.md'), 'utf8');

  assert.equal(plugin.name, 'agy-omni-desktop');
  assert.equal(plugin.version, pkg.version);
  assert.ok(existsSync(join(PLUGIN_DIR, plugin.logo)));
  assert.equal(sidecar.ui_config.views[0].entrypoint, 'SIDECAR_UI_ENTRYPOINT_AUX_PANE');
  assert.equal(mcp.mcpServers['agy-omni-desktop'].command, 'python');
  assert.match(skill, /^---\r?\n[\s\S]*?name:\s*omni-desktop-control\r?\n/m);
});

test('sidecar server fails closed when ANTIGRAVITY_SIDECAR_UI_TOKEN is missing', async () => {
  const app = await startServer({
    env: {
      ANTIGRAVITY_LS_ADDRESS: '127.0.0.1:59999',
      ANTIGRAVITY_CSRF_TOKEN: 'dummy-csrf',
      ANTIGRAVITY_SIDECAR_WEB_PORT: '0',
      ANTIGRAVITY_SIDECAR_UI_TOKEN: '',
    },
  });
  assert.equal(app, null);
});

test('bridge parameter validation rejects invalid mode and path traversal macro names', () => {
  assert.throws(() => validateInspectParams({ mode: 'exec' }), /invalid_mode/);
  assert.throws(() => validateInspectParams({ handle: -5 }), /invalid_handle/);
  assert.throws(() => validateMacroRunParams({ name: '../evil' }), /invalid_macro_name/);
  assert.throws(() => validateMacroRunParams({ name: 'good_name', vars: ['bad'] }), /invalid_vars/);
  assert.throws(() => validateMacroName('a/b'), /invalid_macro_name/);

  const valid = validateInspectParams({ mode: 'hybrid', handle: 1234, grid: true, maxElements: 500 });
  assert.equal(valid.mode, 'hybrid');
  assert.equal(valid.handle, 1234);
  assert.equal(valid.grid, true);
  assert.equal(valid.maxElements, 200);
});

test('bridge reads audit JSONL and macro playbooks from temp directories cleanly', () => {
  const tmp = mkdtempSync(join(tmpdir(), 'omni-sidecar-test-'));
  try {
    const auditDir = join(tmp, 'audit');
    const macroDir = join(tmp, 'macros');
    mkdirSync(auditDir, { recursive: true });
    mkdirSync(macroDir, { recursive: true });

    writeFileSync(
      join(auditDir, 'actions.jsonl'),
      [
        JSON.stringify({ ts: '2026-12-01T00:00:00Z', tool: 'desktop_observe', action: 'windows', ok: true, duration_ms: 12.4 }),
        JSON.stringify({ ts: '2026-12-01T00:01:00Z', tool: 'desktop_act', action: 'hotkey', ok: false, error_code: 'blocked_dangerous_hotkey' }),
      ].join('\n') + '\n',
      'utf8',
    );
    writeFileSync(
      join(macroDir, 'export_fig.json'),
      JSON.stringify({ name: 'export_fig', description: 'Export plot', params: ['filename'], steps: [{ action: 'wait_for', window: 'Origin' }] }),
      'utf8',
    );

    const audit = readAuditLog({ auditDir, limit: 10 });
    assert.equal(audit.total, 2);
    assert.equal(audit.ok_count, 1);
    assert.equal(audit.error_count, 1);
    assert.equal(audit.recent[0].action, 'hotkey');

    const macros = listMacros({ macroDir });
    assert.equal(macros.count, 1);
    assert.equal(macros.macros[0].name, 'export_fig');
    assert.deepEqual(macros.macros[0].params, ['filename']);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test('runBridgeCommand parses JSON output and handles failures safely without shell', async () => {
  const okRes = await runBridgeCommand(['health'], {
    pythonSpec: { command: 'python', pythonPath: '' },
    execFileImpl: (_cmd, _args, opts, cb) => {
      assert.equal(opts.windowsHide, true);
      cb(null, JSON.stringify({ ok: true, python_version: '3.12.0' }) + '\n', '');
    },
  });
  assert.equal(okRes.ok, true);
  assert.equal(okRes.python_version, '3.12.0');

  const errRes = await runBridgeCommand(['health'], {
    pythonSpec: { command: 'python', pythonPath: '' },
    execFileImpl: (_cmd, _args, _opts, cb) => cb(new Error('spawn failed'), '', 'missing module'),
  });
  assert.equal(errRes.ok, false);
  assert.match(errRes.error, /spawn failed/);

  const spec = resolvePythonSpec({ pluginDir: PLUGIN_DIR, env: {} });
  assert.equal(spec.command, 'python');
});

test('Sidecar HTML inline script parses without syntax errors', () => {
  const html = createSidecarHtml();
  const match = html.match(/<script>([\s\S]*?)<\/script>/);
  assert.ok(match && match[1]);
  assert.doesNotThrow(() => new Function(match[1]));
});

test('HTTP server enforces POST-only and X-Sidecar-Token auth against SidecarApp', async t => {
  let sdkFactory;
  if (REAL_SDK_PATH) {
    const sdkUrl = new URL(`file:///${REAL_SDK_PATH.replace(/\\/g, '/')}`).href;
    sdkFactory = () => import(sdkUrl);
  } else {
    // Portable mock matching SidecarApp contract for CI runners without Antigravity installed.
    const { createServer } = await import('node:http');
    sdkFactory = async () => ({
      Response: class Response {
        constructor(body, { contentType = 'text/plain', status = 200, headers } = {}) {
          this.body = body;
          this.contentType = contentType;
          this.status = status;
          this.headers = headers;
        }
      },
      SidecarApp: class SidecarApp {
        #token = process.env.ANTIGRAVITY_SIDECAR_UI_TOKEN;
        #port = Number(process.env.ANTIGRAVITY_SIDECAR_WEB_PORT || 0);
        #pages = new Map();
        #apis = new Map();
        #server;
        page(p, h) { this.#pages.set(p, h); }
        api(p, h, m = 'POST') {
          if (!this.#apis.has(p)) this.#apis.set(p, new Map());
          this.#apis.get(p).set(m.toUpperCase(), h);
        }
        run() {
          const srv = createServer((req, res) => {
            const url = new URL(req.url, 'http://127.0.0.1');
            if (req.method !== 'GET') {
              const tok = req.headers['x-sidecar-token'] || url.searchParams.get('token');
              if (tok !== this.#token) {
                res.writeHead(401, { 'Content-Type': 'application/json' });
                res.end(JSON.stringify({ error: 'unauthorized' }));
                return;
              }
            }
            if (req.method === 'GET' && this.#pages.has(url.pathname)) {
              res.writeHead(200, { 'Content-Type': 'text/html' });
              res.end(this.#pages.get(url.pathname)());
              return;
            }
            const methodMap = this.#apis.get(url.pathname);
            if (methodMap?.has(req.method)) {
              let body = '';
              req.on('data', c => { body += c; });
              req.on('end', async () => {
                const out = await methodMap.get(req.method)(body ? JSON.parse(body) : {});
                if (out && out.contentType && out.body !== undefined) {
                  res.writeHead(out.status || 200, { 'Content-Type': out.contentType, ...out.headers });
                  res.end(out.body);
                  return;
                }
                res.writeHead(200, { 'Content-Type': 'application/json' });
                res.end(JSON.stringify(out));
              });
              return;
            }
            res.writeHead(404);
            res.end('Not found');
          });
          return new Promise(resolveListen => {
            this.#server = srv.listen(this.#port, '127.0.0.1', () => resolveListen(srv));
          });
        }
        close() {
          return new Promise(r => (this.#server ? this.#server.close(() => r()) : r()));
        }
      },
    });
  }

  const net = await import('node:net');
  const freePort = await new Promise((resolvePort, rejectPort) => {
    const probe = net.createServer();
    probe.unref();
    probe.on('error', rejectPort);
    probe.listen(0, '127.0.0.1', () => {
      const addr = probe.address();
      probe.close(() => resolvePort(addr.port));
    });
  });

  const tmp = mkdtempSync(join(tmpdir(), 'omni-http-test-'));
  const token = 'test-ui-token-123';
  const prevEnv = {
    ANTIGRAVITY_LS_ADDRESS: process.env.ANTIGRAVITY_LS_ADDRESS,
    ANTIGRAVITY_CSRF_TOKEN: process.env.ANTIGRAVITY_CSRF_TOKEN,
    ANTIGRAVITY_SIDECAR_WEB_PORT: process.env.ANTIGRAVITY_SIDECAR_WEB_PORT,
    ANTIGRAVITY_SIDECAR_UI_TOKEN: process.env.ANTIGRAVITY_SIDECAR_UI_TOKEN,
  };
  Object.assign(process.env, {
    ANTIGRAVITY_LS_ADDRESS: '127.0.0.1:59999',
    ANTIGRAVITY_CSRF_TOKEN: 'csrf-test',
    ANTIGRAVITY_SIDECAR_WEB_PORT: String(freePort),
    ANTIGRAVITY_SIDECAR_UI_TOKEN: token,
  });

  const app = await startServer({
    loadSdk: sdkFactory,
    env: {
      ...process.env,
      OMNI_DESKTOP_AUDIT_DIR: tmp,
      OMNI_DESKTOP_MACRO_DIR: tmp,
    },
    bridge: {
      health: async () => ({ ok: true, health: { version: '0.3.0' }, policy: {} }),
      windows: async () => ({ ok: true, windows: [] }),
      inspect: async () => ({ ok: true, data: {} }),
      macros: () => listMacros({ macroDir: tmp }),
      macroRun: async () => ({ ok: true }),
      macroDelete: async () => ({ ok: true }),
      macroCompile: async () => ({ ok: true, result: { ok: true, message: 'compiled' } }),
      hudOverlay: async () => ({ ok: true, hud_overlay: false }),
      policyGet: async () => ({ ok: true, policy: {} }),
      policySet: async () => ({ ok: true, policy: {} }),
      audit: limit => readAuditLog({ auditDir: tmp, limit }),
    },
  });
  assert.ok(app);
  t.after(async () => {
    await app.close();
    for (const [k, v] of Object.entries(prevEnv)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
    rmSync(tmp, { recursive: true, force: true });
  });

  const base = `http://127.0.0.1:${freePort}`;
  const getPage = await fetch(`${base}/`);
  assert.equal(getPage.status, 200);

  const getAudit = await fetch(`${base}/api/audit`);
  assert.equal(getAudit.status, 405);

  const unauthPost = await fetch(`${base}/api/audit`, { method: 'POST', body: '{}' });
  assert.equal(unauthPost.status, 401);

  const authPost = await fetch(`${base}/api/audit`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Sidecar-Token': token },
    body: '{}',
  });
  assert.equal(authPost.status, 200);
  const body = await authPost.json();
  assert.equal(body.ok, true);

  const getRecStatus = await fetch(`${base}/api/record/status`);
  assert.equal(getRecStatus.status, 405);

  for (const route of ['/api/hud', '/api/macro/compile', '/api/policy/get', '/api/policy/set']) {
    const getRes = await fetch(`${base}${route}`);
    assert.equal(getRes.status, 405, `GET ${route} must fail closed with 405`);
    const postRes = await fetch(`${base}${route}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Sidecar-Token': token },
      body: '{}',
    });
    assert.equal(postRes.status, 200, `POST ${route} with valid token should succeed`);
  }
});

test('Demo Studio recording validators and asset read sandbox work safely', () => {
  assert.throws(() => validateRecordStartParams({ format: 'avi' }), /invalid_format/);
  assert.throws(() => validateKeyframeParams({ handle: -1 }), /invalid_handle/);

  const rec = validateRecordStartParams({ format: 'both', fps: 60, maxWidth: 1280, name: 'demo', capture: 'screen', zoom: true });
  assert.equal(rec.fps, 30);
  assert.equal(rec.format, 'both');
  assert.equal(rec.capture, 'screen');
  assert.equal(rec.zoom, true);

  const tmp = mkdtempSync(join(tmpdir(), 'omni-rec-asset-'));
  try {
    const recDir = join(tmp, 'recordings');
    const outsideDir = join(tmp, 'outside');
    mkdirSync(recDir, { recursive: true });
    mkdirSync(outsideDir, { recursive: true });
    const pngPath = join(recDir, 'kf_01.png');
    const txtPath = join(recDir, 'secret.txt');
    const outsidePng = join(outsideDir, 'other.png');
    writeFileSync(pngPath, Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]));
    writeFileSync(txtPath, 'nope');
    writeFileSync(outsidePng, Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]));

    const ok = readRecordingAssetDataUri(pngPath, { recordingsDir: recDir });
    assert.equal(ok.ok, true);
    assert.match(ok.data_uri, /^data:image\/png;base64,/);

    assert.throws(() => readRecordingAssetDataUri(txtPath, { recordingsDir: recDir }), /unsupported_asset_type/);
    assert.throws(() => readRecordingAssetDataUri(outsidePng, { recordingsDir: recDir }), /asset_outside_recordings/);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});
