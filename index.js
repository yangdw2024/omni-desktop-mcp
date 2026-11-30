/**
 * Host entry for @yangdw2024/omni-desktop-mcp DSH bundle.
 * Zero external npm dependencies; mounts alongside @deepseek-ai/dsh-mcp-client.
 * Checks whether the Python `omni_desktop_mcp` server is available on startup
 * and exposes optional diagnostics without ever blocking DSH boot.
 */

import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

export const name = 'omni-desktop-ui';

function detectPythonAndModule(preferredPython) {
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
    try {
      const out = execFileSync(
        py,
        ['-c', 'import omni_desktop_mcp, sys; print(omni_desktop_mcp.__version__ + "|" + sys.executable)'],
        { timeout: 3000, encoding: 'utf8', windowsHide: true },
      ).trim();
      if (out) {
        const [version, exe] = out.split('|');
        return { ok: true, version, python: exe || py };
      }
    } catch {
      // try next candidate
    }
  }
  return { ok: false, version: null, python: null };
}

export function apply(ctx, config = {}) {
  const logger = typeof ctx?.logger === 'function' ? ctx.logger('omni-desktop') : null;
  const check = detectPythonAndModule(config?.pythonPath);
  if (check.ok) {
    logger?.info?.(`omni-desktop-mcp ${check.version} detected at ${check.python}`);
  } else {
    logger?.warn?.(
      'omni-desktop-mcp Python package not found on PATH. Run: pip install "omni-desktop-mcp[full]"',
    );
  }
}
