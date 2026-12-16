import { execFile } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { delimiter, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const MACRO_NAME_RE = /^[A-Za-z0-9_-]{1,64}$/;
export const INSPECT_MODES = new Set(['tree', 'screenshot', 'hybrid']);
export const RECORD_FORMATS = new Set(['gif', 'mp4', 'both']);
export const RECORD_CAPTURES = new Set(['auto', 'window', 'screen', 'printwindow']);
export const GHOST_STATES = new Set(['status', 'on', 'off', 'toggle']);

const DEFAULT_PLUGIN_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '../..');

export function resolvePythonSpec({ pluginDir = DEFAULT_PLUGIN_DIR, env = process.env } = {}) {
  const envPy = String(env.OMNI_DESKTOP_PYTHON || '').trim();
  const envPyPath = String(env.OMNI_DESKTOP_PYTHONPATH || '').trim();
  if (envPy) {
    return { command: envPy, pythonPath: envPyPath, source: 'env' };
  }

  const mcpConfigPath = join(pluginDir, 'mcp_config.json');
  if (existsSync(mcpConfigPath)) {
    try {
      const parsed = JSON.parse(readFileSync(mcpConfigPath, 'utf8'));
      const servers = parsed?.mcpServers || {};
      const entry = servers['agy-omni-desktop'] || Object.values(servers)[0];
      const cmd = typeof entry?.command === 'string' ? entry.command.trim() : '';
      const pp = typeof entry?.env?.PYTHONPATH === 'string' ? entry.env.PYTHONPATH.trim() : '';
      if (cmd) {
        return { command: cmd, pythonPath: pp, source: 'mcp_config' };
      }
    } catch {
      // Fall back to PATH python when mcp_config.json cannot be parsed.
    }
  }

  return { command: 'python', pythonPath: '', source: 'default' };
}

export function runBridgeCommand(
  args,
  { pythonSpec = resolvePythonSpec(), execFileImpl = execFile, timeoutMs = 20_000, env = process.env } = {},
) {
  return new Promise(resolvePromise => {
    const childEnv = {
      ...env,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
    };
    if (pythonSpec.pythonPath) {
      childEnv.PYTHONPATH = env.PYTHONPATH
        ? `${pythonSpec.pythonPath}${delimiter}${env.PYTHONPATH}`
        : pythonSpec.pythonPath;
    }

    execFileImpl(
      pythonSpec.command,
      ['-m', 'omni_desktop_mcp.sidecar_bridge', ...args],
      {
        windowsHide: true,
        timeout: timeoutMs,
        maxBuffer: 16 * 1024 * 1024,
        encoding: 'utf8',
        env: childEnv,
      },
      (err, stdout, stderr) => {
        const rawOut = String(stdout || '').trim();
        if (rawOut) {
          const lines = rawOut.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
          for (let i = lines.length - 1; i >= 0; i--) {
            try {
              const parsed = JSON.parse(lines[i]);
              if (parsed && typeof parsed === 'object') {
                resolvePromise(parsed);
                return;
              }
            } catch {
              // Keep scanning lines from the end.
            }
          }
        }
        const detail = err?.message || String(stderr || '').trim() || 'Bridge command failed';
        resolvePromise({ ok: false, error: detail });
      },
    );
  });
}

export function validateInspectParams(body = {}) {
  const mode = typeof body?.mode === 'string' ? body.mode.trim().toLowerCase() : 'hybrid';
  if (!INSPECT_MODES.has(mode)) {
    throw new Error(`invalid_mode: '${mode}' must be tree, screenshot, or hybrid`);
  }

  let handle = null;
  if (body?.handle !== undefined && body?.handle !== null && body?.handle !== '') {
    const n = Number(body.handle);
    if (!Number.isSafeInteger(n) || n <= 0) {
      throw new Error('invalid_handle: handle must be a positive integer');
    }
    handle = n;
  }

  const windowQuery = typeof body?.window === 'string' ? body.window.trim().slice(0, 200) : '';
  const grid = body?.grid === true;
  const annotate = body?.annotate !== false;
  const rawMax = Number(body?.maxElements ?? body?.max_elements ?? 80);
  const maxElements = Number.isFinite(rawMax) ? Math.max(10, Math.min(200, Math.round(rawMax))) : 80;

  return { mode, handle, window: windowQuery, grid, annotate, maxElements };
}

export function validateMacroRunParams(body = {}) {
  const name = typeof body?.name === 'string' ? body.name.trim() : '';
  if (!MACRO_NAME_RE.test(name)) {
    throw new Error(`invalid_macro_name: '${name}' must match ^[A-Za-z0-9_-]{1,64}$`);
  }
  let vars = {};
  if (body?.vars !== undefined && body?.vars !== null) {
    if (typeof body.vars !== 'object' || Array.isArray(body.vars)) {
      throw new Error('invalid_vars: vars must be a plain JSON object');
    }
    vars = body.vars;
  }
  const execute = body?.execute === true;
  return { name, vars, execute };
}

export function validateMacroName(name) {
  const clean = typeof name === 'string' ? name.trim() : '';
  if (!MACRO_NAME_RE.test(clean)) {
    throw new Error(`invalid_macro_name: '${clean}' must match ^[A-Za-z0-9_-]{1,64}$`);
  }
  return clean;
}

export function getAuditDir(env = process.env) {
  const override = String(env.OMNI_DESKTOP_AUDIT_DIR || '').trim();
  return override || join(homedir(), '.omni-desktop', 'audit');
}

export function getMacroDir(env = process.env) {
  const override = String(env.OMNI_DESKTOP_MACRO_DIR || '').trim();
  return override || join(homedir(), '.omni-desktop', 'macros');
}

export function getRecordingsDir(env = process.env) {
  const override = String(env.OMNI_DESKTOP_RECORDINGS_DIR || '').trim();
  return override || join(homedir(), '.omni-desktop', 'recordings');
}

export function validateRecordStartParams(body = {}) {
  let handle = null;
  if (body?.handle !== undefined && body?.handle !== null && body?.handle !== '') {
    const n = Number(body.handle);
    if (!Number.isSafeInteger(n) || n <= 0) {
      throw new Error('invalid_handle: handle must be a positive integer');
    }
    handle = n;
  }
  const windowQuery = typeof body?.window === 'string' ? body.window.trim().slice(0, 200) : '';
  const fmt = typeof body?.format === 'string' ? body.format.trim().toLowerCase() : 'both';
  if (!RECORD_FORMATS.has(fmt)) {
    throw new Error(`invalid_format: '${fmt}' must be gif, mp4, or both`);
  }
  const rawFps = Number(body?.fps ?? 15);
  const fps = Number.isFinite(rawFps) ? Math.max(1, Math.min(30, Math.round(rawFps))) : 15;
  const rawWidth = Number(body?.maxWidth ?? body?.max_width ?? 1280);
  const maxWidth = Number.isFinite(rawWidth) ? Math.max(320, Math.min(3840, Math.round(rawWidth))) : 1280;
  const rawMaxDur = Number(body?.maxDuration ?? body?.max_duration ?? 180);
  const maxDuration = Number.isFinite(rawMaxDur) ? Math.max(5, Math.min(1800, Math.round(rawMaxDur))) : 180;
  const name = typeof body?.name === 'string' ? body.name.trim().slice(0, 64) : '';
  const outputDir = typeof body?.outputDir === 'string' ? body.outputDir.trim().slice(0, 320) : '';
  const capture = typeof body?.capture === 'string' && RECORD_CAPTURES.has(body.capture.trim().toLowerCase())
    ? body.capture.trim().toLowerCase()
    : 'auto';
  const overlay = body?.overlay !== false;
  const zoom = body?.zoom === true;
  const presets = typeof body?.presets === 'string' ? body.presets.trim().slice(0, 160) : '';
  return { handle, window: windowQuery, format: fmt, fps, maxWidth, maxDuration, name, outputDir, capture, overlay, zoom, presets };
}

export function validateKeyframeParams(body = {}) {
  let handle = null;
  if (body?.handle !== undefined && body?.handle !== null && body?.handle !== '') {
    const n = Number(body.handle);
    if (!Number.isSafeInteger(n) || n <= 0) {
      throw new Error('invalid_handle: handle must be a positive integer');
    }
    handle = n;
  }
  const windowQuery = typeof body?.window === 'string' ? body.window.trim().slice(0, 200) : '';
  const label = typeof body?.label === 'string' && body.label.trim() ? body.label.trim().slice(0, 80) : 'keyframe';
  const outputDir = typeof body?.outputDir === 'string' ? body.outputDir.trim().slice(0, 320) : '';
  const rawWidth = Number(body?.maxWidth ?? body?.max_width ?? 1600);
  const maxWidth = Number.isFinite(rawWidth) ? Math.max(320, Math.min(2560, Math.round(rawWidth))) : 1600;
  const grid = body?.grid === true;
  const caption = body?.caption === true;
  return { handle, window: windowQuery, label, outputDir, maxWidth, grid, caption };
}

export function readRecordingAssetDataUri(filePath, { recordingsDir = getRecordingsDir(), maxBytes = 15 * 1024 * 1024 } = {}) {
  const clean = typeof filePath === 'string' ? filePath.trim() : '';
  if (!clean) throw new Error('missing_path');
  const resolved = resolve(clean);
  const ext = resolved.toLowerCase().endsWith('.gif')
    ? 'image/gif'
    : (resolved.toLowerCase().endsWith('.png') ? 'image/png' : '');
  if (!ext) throw new Error('unsupported_asset_type');
  if (!existsSync(resolved)) throw new Error('asset_not_found');
  const st = statSync(resolved);
  if (!st.isFile()) throw new Error('asset_not_file');
  if (st.size > maxBytes) throw new Error('asset_too_large');

  // Allow reading assets inside recordingsDir or any directory containing a state.json / keyframes.jsonl created by Demo Studio.
  const normRoot = resolve(recordingsDir).toLowerCase();
  const normFile = resolved.toLowerCase();
  const parentDir = dirname(resolved);
  const inRecordings = normFile.startsWith(normRoot + '\\') || normFile.startsWith(normRoot + '/');
  const hasStudioMarker = existsSync(join(parentDir, 'state.json')) || existsSync(join(parentDir, 'keyframes.jsonl'));
  if (!inRecordings && !hasStudioMarker) {
    throw new Error('asset_outside_recordings');
  }
  const b64 = readFileSync(resolved).toString('base64');
  return { ok: true, path: resolved, mime: ext, size_bytes: st.size, data_uri: `data:${ext};base64,${b64}` };
}

export function openFolderSafe(dirPath, { execFileImpl = execFile } = {}) {
  const clean = typeof dirPath === 'string' ? dirPath.trim() : '';
  if (!clean) return { ok: false, error: 'missing_dir' };
  const resolved = resolve(clean);
  if (!existsSync(resolved) || !statSync(resolved).isDirectory()) {
    return { ok: false, error: 'dir_not_found' };
  }
  try {
    if (process.platform === 'win32') {
      execFileImpl('explorer.exe', [resolved], { windowsHide: true }, () => {});
    } else if (process.platform === 'darwin') {
      execFileImpl('open', [resolved], {}, () => {});
    } else {
      execFileImpl('xdg-open', [resolved], {}, () => {});
    }
    return { ok: true, path: resolved };
  } catch (err) {
    return { ok: false, error: err?.message || 'open_failed' };
  }
}

export function readAuditLog({ auditDir = getAuditDir(), limit = 50 } = {}) {
  const filePath = join(auditDir, 'actions.jsonl');
  const clampedLimit = Math.max(1, Math.min(200, Number(limit) || 50));
  if (!existsSync(filePath)) {
    return { ok: true, log_path: filePath, total: 0, ok_count: 0, error_count: 0, recent: [] };
  }
  const lines = readFileSync(filePath, 'utf8').split(/\r?\n/);
  const parsed = [];
  let okCount = 0;
  let errCount = 0;
  for (const raw of lines) {
    if (!raw.trim()) continue;
    try {
      const obj = JSON.parse(raw);
      parsed.push(obj);
      if (obj.ok) okCount++;
      else errCount++;
    } catch {
      // Skip malformed partial lines.
    }
  }
  return {
    ok: true,
    log_path: filePath,
    total: parsed.length,
    ok_count: okCount,
    error_count: errCount,
    recent: parsed.slice(-clampedLimit).reverse(),
  };
}

export function listMacros({ macroDir = getMacroDir() } = {}) {
  if (!existsSync(macroDir)) {
    return { ok: true, macro_dir: macroDir, count: 0, macros: [] };
  }
  const files = readdirSync(macroDir).filter(name => name.endsWith('.json')).sort();
  const macros = [];
  for (const file of files) {
    const full = join(macroDir, file);
    try {
      const st = statSync(full);
      if (!st.isFile()) continue;
      const data = JSON.parse(readFileSync(full, 'utf8'));
      const name = typeof data?.name === 'string' && data.name.trim() ? data.name.trim() : file.replace(/\.json$/i, '');
      const steps = Array.isArray(data?.steps) ? data.steps : [];
      macros.push({
        name,
        description: typeof data?.description === 'string' ? data.description : '',
        params: Array.isArray(data?.params) ? data.params : [],
        step_count: steps.length,
        steps,
        updated_at: typeof data?.updated_at === 'string' ? data.updated_at : '',
      });
    } catch {
      // Skip unreadable or invalid macro files.
    }
  }
  return { ok: true, macro_dir: macroDir, count: macros.length, macros };
}

export function createBridge({ pluginDir = DEFAULT_PLUGIN_DIR, env = process.env, execFileImpl = execFile } = {}) {
  const pythonSpec = resolvePythonSpec({ pluginDir, env });
  const run = (args, timeoutMs = 20_000) => runBridgeCommand(args, { pythonSpec, execFileImpl, timeoutMs, env });

  return {
    pythonSpec,
    health: () => run(['health'], 15_000),
    windows: () => run(['windows'], 15_000),
    inspect: params => {
      const clean = validateInspectParams(params);
      const args = ['inspect', '--mode', clean.mode, '--max-elements', String(clean.maxElements)];
      if (clean.handle !== null) {
        args.push('--handle', String(clean.handle));
      } else if (clean.window) {
        args.push('--window', clean.window);
      }
      if (clean.grid) args.push('--grid');
      if (!clean.annotate) args.push('--no-annotate');
      return run(args, 25_000);
    },
    macros: () => listMacros({ macroDir: getMacroDir(env) }),
    macroRun: params => {
      const clean = validateMacroRunParams(params);
      const args = ['macro-run', '--name', clean.name, '--vars-json', JSON.stringify(clean.vars)];
      if (clean.execute) args.push('--execute');
      return run(args, 30_000);
    },
    macroDelete: name => {
      const clean = validateMacroName(name);
      return run(['macro-delete', '--name', clean], 15_000);
    },
    macroCompile: (params = {}) => {
      const args = ['macro-compile'];
      const rawName = typeof params?.name === 'string' ? params.name.trim() : '';
      if (rawName) args.push('--name', validateMacroName(rawName));
      const win = typeof params?.window === 'string' ? params.window.trim().slice(0, 200) : '';
      if (win) args.push('--window', win);
      const rawLimit = Number(params?.limit ?? 40);
      const limit = Number.isFinite(rawLimit) ? Math.max(1, Math.min(200, Math.round(rawLimit))) : 40;
      args.push('--limit', String(limit));
      if (params?.dryRun === true || params?.dry_run === true) args.push('--dry-run');
      if (params?.parameterize === false) args.push('--no-parameterize');
      return run(args, 20_000);
    },
    hudOverlay: state => {
      const s = typeof state === 'string' && GHOST_STATES.has(state.trim().toLowerCase()) ? state.trim().toLowerCase() : 'status';
      return run(['hud-overlay', '--state', s], 10_000);
    },
    policyGet: () => run(['policy-get'], 10_000),
    policySet: (params = {}) => {
      const args = ['policy-set'];
      if (params?.reset === true) {
        args.push('--reset');
      } else {
        const policyObj = params?.policy && typeof params.policy === 'object' ? params.policy : params;
        args.push('--policy-json', JSON.stringify(policyObj || {}));
      }
      return run(args, 10_000);
    },
    audit: limit => readAuditLog({ auditDir: getAuditDir(env), limit }),
    recordStart: params => {
      const clean = validateRecordStartParams(params);
      const args = [
        'record-start',
        '--fps', String(clean.fps),
        '--max-width', String(clean.maxWidth),
        '--format', clean.format,
        '--max-duration', String(clean.maxDuration),
        '--capture', clean.capture,
      ];
      if (!clean.overlay) args.push('--no-overlay');
      if (clean.zoom) args.push('--zoom');
      if (clean.presets) args.push('--presets', clean.presets);
      if (clean.handle !== null) args.push('--handle', String(clean.handle));
      else if (clean.window) args.push('--window', clean.window);
      if (clean.name) args.push('--name', clean.name);
      if (clean.outputDir) args.push('--output-dir', clean.outputDir);
      return run(args, 15_000);
    },
    ghostCursor: state => {
      const s = typeof state === 'string' && GHOST_STATES.has(state.trim().toLowerCase()) ? state.trim().toLowerCase() : 'status';
      return run(['ghost-cursor', '--state', s], 10_000);
    },
    mediaDoctor: () => run(['media-doctor'], 20_000),
    recordKeyframe: params => {
      const clean = validateKeyframeParams(params);
      const args = ['record-keyframe', '--label', clean.label, '--max-width', String(clean.maxWidth)];
      if (clean.handle !== null) args.push('--handle', String(clean.handle));
      else if (clean.window) args.push('--window', clean.window);
      if (clean.outputDir) args.push('--output-dir', clean.outputDir);
      if (clean.grid) args.push('--grid');
      if (clean.caption) args.push('--caption');
      return run(args, 20_000);
    },
    recordStop: () => run(['record-stop'], 60_000),
    recordStatus: () => run(['record-status'], 10_000),
    recordings: () => run(['recordings'], 10_000),
    readAsset: filePath => readRecordingAssetDataUri(filePath, { recordingsDir: getRecordingsDir(env) }),
    openFolder: dirPath => openFolderSafe(dirPath, { execFileImpl }),
  };
}
