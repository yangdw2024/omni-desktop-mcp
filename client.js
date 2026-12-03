/**
 * Client UI module for @yangdw2024/omni-desktop-mcp.
 * Pure React.createElement + DSH theme tokens (--dsw-alias-*), zero forbidden imports.
 */
window.__ModuleLoader__.load({
  id: '@yangdw2024/omni-desktop-mcp',
  factory(require) {
    const React = require('react');
    const h = React.createElement;

    const PKG_NAME = '@yangdw2024/omni-desktop-mcp';

    function getCopy(ctx) {
      let lang = 'en';
      try {
        lang = String(ctx?.locale?.getSnapshot?.()?.active || 'en').toLowerCase();
      } catch {
        // default en
      }
      if (lang.startsWith('zh')) {
        return {
          heading: 'Omni-Desktop-MCP 控制引擎',
          subtitle: 'Windows 工业级桌面自动化（COM UIA + 后台 PrintWindow + RapidOCR/WinRT + Macro v2 + JSONL 审计）',
          installTitle: '1. Python 服务端安装',
          installCmd: 'pip install -U "omni-desktop-mcp[full]"',
          toolsTitle: '2. 已暴露的 3 个稳定 MCP 工具',
          toolsDesc: 'desktop_observe（窗口/UIA 增量/OCR/模板/SoM 网格）、desktop_act（后台优先三级投递/find_and_act/wait_until_stable/剪贴板文件直传/宏录制回放）、desktop_status（健康/宏库/JSONL 审计）。',
          pathTitle: '3. 如未加入系统 PATH',
          pathDesc: '请在桌面配置或 cordis.patch.yml 中将 mcp-client 的 command 改为实际 python.exe 绝对路径，或运行 omni-desktop-mcp-install --apply 同步到 Antigravity / Codex / Trae CN。',
          copied: '已复制命令',
          copy: '复制安装命令',
        };
      }
      return {
        heading: 'Omni-Desktop-MCP Engine',
        subtitle: 'Industrial Windows desktop automation (COM UIA + PrintWindow + RapidOCR/WinRT + Macro v2 + JSONL Audit)',
        installTitle: '1. Install Python Server',
        installCmd: 'pip install -U "omni-desktop-mcp[full]"',
        toolsTitle: '2. Exposed MCP Tools (3 stable entries)',
        toolsDesc: 'desktop_observe (windows, UIA diff, OCR, template matching, SoM grid), desktop_act (3-tier delivery, find_and_act, wait_until_stable, CF_HDROP clipboard, Macro v2), desktop_status (health, macros, JSONL audit).',
        pathTitle: '3. Custom Python PATH',
        pathDesc: 'If python is not on DSH PATH, set the absolute python.exe path in command, or run omni-desktop-mcp-install --apply to sync Antigravity, Codex, and Trae CN.',
        copied: 'Copied',
        copy: 'Copy install command',
      };
    }

    function BundleConfigCard({ ctx }) {
      const [copied, setCopied] = React.useState(false);
      const [, setLocaleTick] = React.useState(0);
      const timerRef = React.useRef(null);

      React.useEffect(() => {
        if (typeof ctx?.locale?.subscribe === 'function') {
          return ctx.locale.subscribe(() => setLocaleTick((v) => v + 1));
        }
        return undefined;
      }, []);

      React.useEffect(() => {
        return () => {
          if (timerRef.current !== null) {
            clearTimeout(timerRef.current);
            timerRef.current = null;
          }
        };
      }, []);

      const c = getCopy(ctx);

      const cardStyle = {
        display: 'flex',
        flexDirection: 'column',
        gap: '10px',
        padding: '14px 16px',
        borderRadius: '10px',
        border: '1px solid var(--dsw-alias-border-subtle, rgba(128,128,128,0.22))',
        background: 'var(--dsw-alias-bg-surface, transparent)',
        color: 'var(--dsw-alias-text-primary, inherit)',
        fontSize: '13px',
        lineHeight: '1.55',
      };

      const codeStyle = {
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '8px',
        padding: '8px 10px',
        borderRadius: '6px',
        background: 'var(--dsw-alias-bg-subtle, rgba(128,128,128,0.1))',
        fontFamily: 'monospace',
        fontSize: '12px',
        overflowX: 'auto',
      };

      const btnStyle = {
        flexShrink: 0,
        padding: '4px 10px',
        borderRadius: '6px',
        border: '1px solid var(--dsw-alias-border-subtle, rgba(128,128,128,0.3))',
        background: 'var(--dsw-alias-bg-surface, transparent)',
        color: 'var(--dsw-alias-text-primary, inherit)',
        cursor: 'pointer',
        fontSize: '12px',
      };

      const mutedStyle = {
        margin: 0,
        color: 'var(--dsw-alias-text-secondary, inherit)',
        opacity: 0.85,
        fontSize: '12.5px',
      };

      const handleCopy = () => {
        try {
          navigator?.clipboard?.writeText?.(c.installCmd);
          setCopied(true);
          if (timerRef.current !== null) clearTimeout(timerRef.current);
          timerRef.current = setTimeout(() => {
            timerRef.current = null;
            setCopied(false);
          }, 1800);
        } catch {
          // ignore clipboard denial
        }
      };

      return h(
        'div',
        { style: cardStyle },
        h('div', { style: { fontWeight: 600, fontSize: '14px' } }, c.heading),
        h('p', { style: mutedStyle }, c.subtitle),
        h('div', { style: { fontWeight: 500 } }, c.installTitle),
        h(
          'div',
          { style: codeStyle },
          h('code', null, c.installCmd),
          h('button', { type: 'button', style: btnStyle, onClick: handleCopy }, copied ? c.copied : c.copy),
        ),
        h('div', { style: { fontWeight: 500 } }, c.toolsTitle),
        h('p', { style: mutedStyle }, c.toolsDesc),
        h('div', { style: { fontWeight: 500 } }, c.pathTitle),
        h('p', { style: mutedStyle }, c.pathDesc),
      );
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        if (!ctx?.slots?.inject || !ctx?.slots?.register) return;
        ctx.slots.inject('plugins.bundle.config', () =>
          ctx.slots.register(
            {
              name: 'plugins.bundle.config',
              key: PKG_NAME,
            },
            () => h(BundleConfigCard, { ctx }),
          ),
        );
      },
    };
  },
});
