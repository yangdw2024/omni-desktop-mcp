/**
 * Host entry for @yangdw2024/omni-desktop-mcp DSH bundle.
 * Zero external npm dependencies; mounts alongside @deepseek-ai/dsh-mcp-client.
 * Probes Python `omni_desktop_mcp` asynchronously without blocking DSH boot
 * or printing noisy Python tracebacks to host stderr.
 */

import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);

export const name = 'omni-desktop-ui';

async function detectPythonAndModule(preferredPython, signal) {
  const candidates = [];
  if (preferredPython && typeof preferredPython === 'string' && preferredPython.trim()) {
    candidates.push(preferredPython.trim());
  }
  const isolatedVenv = path.join(os.homedir(), '.omni-desktop', 'venv', 'Scripts', 'python.exe');
  if (fs.existsSync(isolatedVenv)) {
    candidates.push(isolatedVenv);
  }
  candidates.push('python', 'python3');

  for (const py of candidates) {
    if (signal?.aborted) break;
    try {
      const { stdout } = await execFileAsync(
        py,
        ['-c', 'import omni_desktop_mcp, sys; print(omni_desktop_mcp.__version__ + "|" + sys.executable)'],
        { timeout: 3000, encoding: 'utf8', windowsHide: true, signal },
      );
      const out = String(stdout || '').trim();
      if (out) {
        const [version, exe] = out.split('|');
        return { ok: true, version, python: exe || py };
      }
    } catch {
      // try next candidate silently
    }
  }
  return { ok: false, version: null, python: null };
}

export function apply(ctx, config = {}) {
  const logger = typeof ctx?.logger === 'function' ? ctx.logger('omni-desktop') : null;
  const ac = new AbortController();
  const runCheck = () => {
    void detectPythonAndModule(config?.pythonPath, ac.signal).then((check) => {
      if (ac.signal.aborted) return;
      if (check.ok) {
        logger?.info?.(`omni-desktop-mcp ${check.version} detected at ${check.python}`);
      } else {
        logger?.warn?.(
          'omni-desktop-mcp Python package not found on PATH. Run: pip install "omni-desktop-mcp[full]"',
        );
      }
    });
  };
  if (typeof ctx?.effect === 'function') {
    ctx.effect(() => {
      runCheck();
      return () => ac.abort();
    }, 'omni-desktop: python probe');
  } else {
    runCheck();
  }
}
