export function createSidecarHtml() {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Omni Desktop Control</title>
  <script src="/preload.js"></script>
  <style>
    :root {
      --od-bg: var(--background, #0d1117);
      --od-fg: var(--foreground, #e6edf3);
      --od-muted: color-mix(in srgb, var(--foreground, #e6edf3) 76%, transparent);
      --od-card: color-mix(in srgb, var(--foreground, #e6edf3) 5%, var(--od-bg));
      --od-card-hover: color-mix(in srgb, var(--foreground, #e6edf3) 10%, var(--od-bg));
      --od-border: color-mix(in srgb, var(--foreground, #e6edf3) 15%, transparent);
      --od-accent: #3b82f6;
      --od-accent-soft: rgba(59, 130, 246, 0.16);
      --od-ok: #10b981;
      --od-ok-soft: rgba(16, 185, 129, 0.15);
      --od-warn: #f59e0b;
      --od-warn-soft: rgba(245, 158, 11, 0.15);
      --od-err: #ef4444;
      --od-err-soft: rgba(239, 68, 68, 0.16);
      --od-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: var(--od-bg);
      color: var(--od-fg);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      font-size: 12.5px;
      line-height: 1.45;
      height: 100%;
    }
    .app { display: flex; flex-direction: column; height: 100vh; overflow: hidden; }
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 10px 12px;
      border-bottom: 1px solid var(--od-border);
      background: var(--od-card);
      flex-shrink: 0;
    }
    .brand { display: flex; align-items: center; gap: 8px; min-width: 0; }
    .brand-title { font-weight: 600; font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 500;
      border: 1px solid var(--od-border);
      background: var(--od-card);
      white-space: nowrap;
    }
    .pill.ok { color: var(--od-ok); background: var(--od-ok-soft); border-color: transparent; }
    .pill.warn { color: var(--od-warn); background: var(--od-warn-soft); border-color: transparent; }
    .pill.err { color: var(--od-err); background: var(--od-err-soft); border-color: transparent; }
    .pill.info { color: var(--od-accent); background: var(--od-accent-soft); border-color: transparent; }
    .rec-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--od-err);
      display: inline-block;
      animation: pulse 1.1s infinite ease-in-out;
    }
    @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.25; } }
    .top-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
    button {
      font: inherit;
      color: var(--od-fg);
      background: var(--od-card);
      border: 1px solid var(--od-border);
      border-radius: 6px;
      padding: 4px 10px;
      cursor: pointer;
      transition: background 0.12s, border-color 0.12s;
      white-space: nowrap;
    }
    button:hover:not(:disabled) { background: var(--od-card-hover); border-color: color-mix(in srgb, var(--od-fg) 30%, transparent); }
    button:disabled { opacity: 0.5; cursor: not-allowed; }
    button.primary { background: var(--od-accent); color: #fff; border-color: var(--od-accent); font-weight: 500; }
    button.primary:hover:not(:disabled) { filter: brightness(1.08); }
    button.danger { color: var(--od-err); border-color: color-mix(in srgb, var(--od-err) 45%, transparent); }
    button.danger:hover:not(:disabled) { background: var(--od-err-soft); }
    button.rec-active { background: var(--od-err); color: #fff; border-color: var(--od-err); font-weight: 500; }
    button.sm { padding: 2px 8px; font-size: 11.5px; }
    .tabs {
      display: flex;
      gap: 2px;
      padding: 6px 12px 0;
      border-bottom: 1px solid var(--od-border);
      flex-shrink: 0;
      overflow-x: auto;
    }
    .tab {
      background: transparent;
      border: none;
      border-bottom: 2px solid transparent;
      border-radius: 0;
      padding: 6px 10px;
      color: var(--od-muted);
      font-weight: 500;
    }
    .tab.active { color: var(--od-fg); border-bottom-color: var(--od-accent); background: transparent; }
    .content { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 10px; }
    .panel { display: none; flex-direction: column; gap: 10px; }
    .panel.active { display: flex; }
    .card {
      background: var(--od-card);
      border: 1px solid var(--od-border);
      border-radius: 8px;
      padding: 10px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .between { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
    .muted { color: var(--od-muted); font-size: 11.5px; }
    .mono { font-family: var(--od-mono); font-size: 11.5px; }
    input[type="text"], select {
      background: var(--od-bg);
      color: var(--od-fg);
      border: 1px solid var(--od-border);
      border-radius: 6px;
      padding: 4px 8px;
      font: inherit;
    }
    input[type="text"] { min-width: 120px; flex: 1; }
    .win-list { display: flex; flex-direction: column; gap: 5px; max-height: 200px; overflow-y: auto; }
    .win-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 6px 8px;
      border: 1px solid var(--od-border);
      border-radius: 6px;
      background: var(--od-bg);
      cursor: pointer;
    }
    .win-item:hover { background: var(--od-card-hover); }
    .win-item.selected { border-color: var(--od-accent); background: var(--od-accent-soft); }
    .win-title { font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .preview-box {
      border: 1px solid var(--od-border);
      border-radius: 6px;
      background: #05070a;
      overflow: hidden;
      text-align: center;
    }
    .preview-box img { max-width: 100%; max-height: 300px; display: block; margin: 0 auto; object-fit: contain; }
    .el-list { display: flex; flex-direction: column; gap: 4px; max-height: 250px; overflow-y: auto; }
    .el-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 5px 8px;
      border-radius: 6px;
      border: 1px solid var(--od-border);
      background: var(--od-bg);
      font-size: 11.5px;
    }
    .el-item.clickable { cursor: pointer; }
    .el-item.clickable:hover { background: var(--od-card-hover); border-color: var(--od-accent); }
    .kpi-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
    .kpi { background: var(--od-card); border: 1px solid var(--od-border); border-radius: 8px; padding: 8px 10px; }
    .kpi-val { font-size: 18px; font-weight: 700; margin-top: 2px; }
    .status-banner { padding: 7px 10px; border-radius: 6px; font-size: 12px; display: none; }
    .status-banner.show { display: block; }
    .status-banner.ok { background: var(--od-ok-soft); color: var(--od-ok); }
    .status-banner.err { background: var(--od-err-soft); color: var(--od-err); }
    .status-banner.info { background: var(--od-accent-soft); color: var(--od-accent); }
    .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .thumb-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; }
    .thumb-card {
      border: 1px solid var(--od-border);
      border-radius: 6px;
      background: var(--od-bg);
      padding: 6px;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .thumb-card img { width: 100%; height: 96px; object-fit: contain; background: #05070a; border-radius: 4px; }
    pre.code {
      margin: 0;
      padding: 8px;
      border-radius: 6px;
      background: var(--od-bg);
      border: 1px solid var(--od-border);
      overflow-x: auto;
      font-family: var(--od-mono);
      font-size: 11px;
      white-space: pre-wrap;
      word-break: break-word;
    }
  </style>
</head>
<body>
<div class="app">
  <div class="topbar">
    <div class="brand">
      <span class="brand-title" id="brandTitle">Omni Desktop Control</span>
      <span class="pill" id="healthPill">Checking...</span>
      <span class="pill err" id="recTopPill" style="display:none;"><span class="rec-dot"></span><span id="recTopText">REC</span></span>
    </div>
    <div class="top-actions">
      <button class="sm" id="btnHudOverlay" title="切换零常驻鼠标穿透 HUD 状态浮层（空闲 0% CPU）">HUD: 关</button>
      <button class="sm" id="btnGhostCursor" title="切换桌面半透明 AI 幽灵光标（不抢鼠标焦点）">幽灵光标: 关</button>
      <button class="sm" id="btnLang">EN / 中文</button>
      <button class="sm" id="btnRefreshAll" data-i18n="refresh">刷新</button>
    </div>
  </div>

  <div class="tabs">
    <button class="tab active" data-tab="inspector" data-i18n="tabInspector">窗口与透视</button>
    <button class="tab" data-tab="studio" data-i18n="tabStudio">录屏工坊</button>
    <button class="tab" data-tab="macros" data-i18n="tabMacros">宏剧本 v2</button>
    <button class="tab" data-tab="audit" data-i18n="tabAudit">安全审计</button>
    <button class="tab" data-tab="actions" data-i18n="tabActions">快捷任务</button>
  </div>

  <div class="content">
    <div id="banner" class="status-banner"></div>

    <!-- Tab 1: Windows & Visual Inspector -->
    <section class="panel active" id="panel-inspector">
      <div class="card">
        <div class="between">
          <strong data-i18n="winTitle">桌面可见窗口</strong>
          <button class="primary sm" id="btnScanWindows" data-i18n="scanWindows">扫描窗口</button>
        </div>
        <div id="winList" class="win-list">
          <div class="muted" data-i18n="clickScanHint">点击「扫描窗口」读取当前桌面窗口列表（不抢占焦点）。</div>
        </div>
      </div>

      <div class="card">
        <div class="between">
          <strong data-i18n="inspectTitle">后台 PrintWindow 透视与 UIA 树</strong>
          <div class="row">
            <select id="selMode">
              <option value="hybrid">Hybrid (UIA + OCR + 图)</option>
              <option value="tree">Tree (仅 UIA 树)</option>
              <option value="screenshot">Screenshot (仅截图)</option>
            </select>
            <label class="row muted" style="gap:4px;cursor:pointer;">
              <input type="checkbox" id="chkGrid" />
              <span data-i18n="somGrid">SoM 网格</span>
            </label>
            <button class="primary sm" id="btnInspect" data-i18n="inspectBtn">后台抓取</button>
          </div>
        </div>
        <div class="row">
          <button class="sm" id="btnQuickKeyframe" data-i18n="saveKeyframe">存为关键图 PNG</button>
          <button class="sm" id="btnGoRecordWin" data-i18n="recordThisWin">去录屏工坊录制此窗口</button>
          <span id="inspectMeta" class="muted"></span>
        </div>
        <div id="previewBox" class="preview-box" style="display:none;">
          <img id="previewImg" alt="Desktop background preview" />
        </div>
        <div class="row" id="elementFilterRow" style="display:none;">
          <input type="text" id="inpFilterEl" placeholder="筛选控件名称 / 类型 / ref（点击任意行复制动作指令）..." />
          <button class="sm" id="btnSendInspectToChat" data-i18n="sendToChat">发送到对话</button>
        </div>
        <div id="elList" class="el-list"></div>
      </div>
    </section>

    <!-- Tab 2: Demo Studio (Window Recorder & Keyframes) -->
    <section class="panel" id="panel-studio">
      <div class="card">
        <div class="between">
          <strong data-i18n="studioTitle">Demo Studio · 纯窗口后台录屏与关键图</strong>
          <span class="pill" id="ffmpegPill" style="cursor:pointer;" title="点击检测 FFmpeg / 硬件编码器 / WGC">ffmpeg: ...</span>
        </div>
        <div class="muted" id="studioTargetInfo">当前录制目标：前台活跃窗口（可在「窗口与透视」中点选任意窗口锁定）</div>
        <div class="grid2">
          <label class="row"><span class="muted">名称</span><input type="text" id="inpRecName" placeholder="demo" value="demo" /></label>
          <label class="row"><span class="muted">格式</span>
            <select id="selRecFormat" style="flex:1;">
              <option value="both">GIF + MP4 (推荐)</option>
              <option value="gif">仅 GIF (零依赖)</option>
              <option value="mp4">仅 MP4 (需 ffmpeg)</option>
            </select>
          </label>
          <label class="row"><span class="muted">帧率</span>
            <select id="selRecFps" style="flex:1;">
              <option value="10">10 fps (小体积)</option>
              <option value="15" selected>15 fps (推荐)</option>
              <option value="24">24 fps (流畅)</option>
              <option value="30">30 fps (高帧率)</option>
            </select>
          </label>
          <label class="row"><span class="muted">最大宽度</span>
            <select id="selRecWidth" style="flex:1;">
              <option value="960">960 px</option>
              <option value="1280" selected>1280 px (GitHub 推荐)</option>
              <option value="1920">1920 px (1080p 高清)</option>
            </select>
          </label>
          <label class="row"><span class="muted">抓帧源</span>
            <select id="selRecCapture" style="flex:1;">
              <option value="auto" selected>自动 (WGC / PrintWindow)</option>
              <option value="window">窗口 WGC (可遮挡)</option>
              <option value="screen">屏幕裁剪 WGC (含弹出菜单)</option>
              <option value="printwindow">PrintWindow (纯后台)</option>
            </select>
          </label>
          <label class="row"><span class="muted">额外预设</span>
            <select id="selRecPreset" style="flex:1;">
              <option value="" selected>无 (仅 GIF / MP4)</option>
              <option value="github-mp4">GitHub MP4 (&lt;10MB)</option>
              <option value="bilibili">Bilibili 1080p</option>
              <option value="douyin">抖音 / Shorts 9:16</option>
              <option value="xiaohongshu">小红书 3:4</option>
              <option value="x">X / Twitter</option>
              <option value="youtube">YouTube 1440p</option>
            </select>
          </label>
        </div>
        <div class="row" style="gap:12px;">
          <label class="row muted" style="gap:4px;cursor:pointer;"><input type="checkbox" id="chkRecOverlay" checked /><span>合成虚拟光标与点击涟漪</span></label>
          <label class="row muted" style="gap:4px;cursor:pointer;"><input type="checkbox" id="chkRecZoom" /><span>操作跟随自动放大</span></label>
        </div>
        <div class="row">
          <input type="text" id="inpRecDir" placeholder="输出目录（留空默认 ~/.omni-desktop/recordings）" />
          <button class="sm" id="btnUseWorkspaceDir" data-i18n="useWsDir">存到当前项目 docs/screenshots</button>
        </div>
        <div class="row">
          <button class="primary" id="btnRecStart" data-i18n="recStart">开始后台录制</button>
          <button class="rec-active" id="btnRecStop" disabled data-i18n="recStop">停止并导出</button>
          <input type="text" id="inpKfLabel" placeholder="关键帧标签 (如 01_main_ui)" value="01_step" />
          <label class="row muted" style="gap:4px;cursor:pointer;"><input type="checkbox" id="chkKfCaption" checked /><span>水印</span></label>
          <button class="sm" id="btnRecKeyframe" data-i18n="markKf">截关键图</button>
        </div>
        <div id="recLiveStatus" class="muted mono"></div>
      </div>

      <div class="card" id="recPreviewCard" style="display:none;">
        <div class="between">
          <strong data-i18n="previewAssets">导出成果预览</strong>
          <div class="row">
            <button class="sm" id="btnCopyMarkdown" data-i18n="copyMd">复制 Markdown</button>
            <button class="sm" id="btnOpenRecFolder" data-i18n="openFolder">打开文件夹</button>
          </div>
        </div>
        <div id="recGifBox" class="preview-box" style="display:none;">
          <img id="recGifImg" alt="Recorded GIF demo" />
        </div>
        <div id="recMetaSummary" class="muted mono"></div>
        <div id="recThumbs" class="thumb-grid"></div>
      </div>

      <div class="card">
        <div class="between">
          <strong data-i18n="recHistory">历史录制会话</strong>
          <button class="sm" id="btnLoadRecordings" data-i18n="refresh">刷新</button>
        </div>
        <div id="recSessionsList" class="win-list"></div>
      </div>
    </section>

    <!-- Tab 3: Macros v2 -->
    <section class="panel" id="panel-macros">
      <div class="card">
        <div class="between">
          <strong>Audit-to-Macro 一键编译 (v0.7)</strong>
          <span class="pill info">多锚点自愈</span>
        </div>
        <div class="muted">将最近成功执行的审计轨迹自动去重、参数化并编译为带 UIA/OCR/相对坐标多锚点的 Macro v2 剧本。</div>
        <div class="row">
          <input type="text" id="inpCompileName" placeholder="新剧本名称 (如 nightly_export)" />
          <input type="text" id="inpCompileWindow" placeholder="限定窗口关键字 (可选)" />
          <button class="sm" id="btnCompilePreview">预演编译</button>
          <button class="primary sm" id="btnCompileSave">编译并保存</button>
        </div>
        <pre id="compilePreviewPre" class="code" style="display:none;"></pre>
      </div>
      <div class="card">
        <div class="between">
          <strong data-i18n="macroTitle">已保存的 Macro v2 剧本</strong>
          <button class="sm" id="btnLoadMacros" data-i18n="reloadMacros">刷新剧本</button>
        </div>
        <div id="macroDirText" class="muted mono"></div>
        <div id="macroList" class="win-list" style="max-height:none;"></div>
      </div>
      <div class="card" id="macroDetailCard" style="display:none;">
        <div class="between">
          <strong id="macroSelectedName"></strong>
          <div class="row">
            <button class="sm" id="btnMacroDryRun" data-i18n="dryRun">预演校验 (Dry-Run)</button>
            <button class="primary sm" id="btnMacroExecute" data-i18n="execMacro">执行宏</button>
            <button class="danger sm" id="btnMacroDelete" data-i18n="delMacro">删除</button>
          </div>
        </div>
        <div id="macroVarsBox" class="row"></div>
        <pre id="macroStepsPre" class="code"></pre>
      </div>
    </section>

    <!-- Tab 4: Audit & Guardrails -->
    <section class="panel" id="panel-audit">
      <div class="kpi-grid">
        <div class="kpi"><div class="muted" data-i18n="kpiTotal">总记录</div><div class="kpi-val" id="kpiTotal">0</div></div>
        <div class="kpi"><div class="muted" data-i18n="kpiOk">成功</div><div class="kpi-val" style="color:var(--od-ok)" id="kpiOk">0</div></div>
        <div class="kpi"><div class="muted" data-i18n="kpiErr">拦截/失败</div><div class="kpi-val" style="color:var(--od-err)" id="kpiErr">0</div></div>
      </div>
      <div class="card">
        <div class="between">
          <strong data-i18n="auditTitle">JSONL 操作审计流水</strong>
          <div class="row">
            <label class="row muted" style="gap:4px;cursor:pointer;">
              <input type="checkbox" id="chkAuditAuto" />
              <span>自动刷新 (3s)</span>
            </label>
            <select id="selAuditFilter">
              <option value="all">All</option>
              <option value="ok">OK</option>
              <option value="err">Error/Blocked</option>
            </select>
            <button class="sm" id="btnLoadAudit" data-i18n="refresh">刷新</button>
          </div>
        </div>
        <div id="auditLogPath" class="muted mono"></div>
        <div id="auditList" class="el-list" style="max-height:280px;"></div>
      </div>
      <div class="card">
        <div class="between">
          <strong data-i18n="policyTitle">安全护栏策略 (Policy Gate)</strong>
          <div class="row">
            <button class="sm" id="btnPolicyReset">恢复默认</button>
            <button class="primary sm" id="btnPolicySave">保存策略</button>
          </div>
        </div>
        <div class="row" style="gap:12px;">
          <label class="row muted" style="gap:4px;cursor:pointer;">
            <input type="checkbox" id="chkPolicyConfirmText" />
            <span>文本输入/剪贴板写入需确认 (confirm_text_input)</span>
          </label>
        </div>
        <div class="grid2">
          <label class="row"><span class="muted">拦截进程</span><input type="text" id="inpPolicyBlockedProc" placeholder="逗号分隔, 如 bank.exe,wallet.exe" /></label>
          <label class="row"><span class="muted">敏感按钮词</span><input type="text" id="inpPolicyKeywords" placeholder="Delete,Pay,Confirm,删除,支付,确认..." /></label>
        </div>
        <pre id="policyPre" class="code"></pre>
      </div>
    </section>

    <!-- Tab 5: Quick Actions -->
    <section class="panel" id="panel-actions">
      <div class="card">
        <strong data-i18n="quickTitle">一键派发桌面任务给 Antigravity</strong>
        <div class="muted" data-i18n="quickDesc">直接将桌面观察、录制或自动化任务发送到当前对话（无活跃对话时新建对话）。</div>
        <div id="quickPromptsList" class="win-list" style="max-height:none;"></div>
      </div>
    </section>
  </div>
</div>

<script>
(function() {
  const I18N = {
    zh: {
      refresh: '刷新',
      tabInspector: '窗口与透视',
      tabStudio: '录屏工坊',
      tabMacros: '宏剧本 v2',
      tabAudit: '安全审计',
      tabActions: '快捷任务',
      winTitle: '桌面可见窗口',
      scanWindows: '扫描窗口',
      clickScanHint: '点击「扫描窗口」读取当前桌面窗口列表（不抢占焦点）。',
      inspectTitle: '后台 PrintWindow 透视与 UIA 树',
      somGrid: 'SoM 网格',
      inspectBtn: '后台抓取',
      saveKeyframe: '存为关键图 PNG',
      recordThisWin: '去录屏工坊录制此窗口',
      sendToChat: '发送到对话',
      studioTitle: 'Demo Studio · 纯窗口后台录屏与关键图',
      useWsDir: '存到当前项目 docs/screenshots',
      recStart: '开始后台录制',
      recStop: '停止并导出',
      markKf: '截关键图',
      previewAssets: '导出成果预览',
      copyMd: '复制 Markdown',
      openFolder: '打开文件夹',
      recHistory: '历史录制会话',
      macroTitle: '已保存的 Macro v2 剧本',
      reloadMacros: '刷新剧本',
      dryRun: '预演校验 (Dry-Run)',
      execMacro: '执行宏',
      delMacro: '删除',
      kpiTotal: '总记录',
      kpiOk: '成功',
      kpiErr: '拦截/失败',
      auditTitle: 'JSONL 操作审计流水',
      policyTitle: '安全护栏策略',
      quickTitle: '一键派发桌面任务给 Antigravity',
      quickDesc: '直接将桌面观察、录制或自动化任务发送到当前对话（无活跃对话时新建对话）。',
    },
    en: {
      refresh: 'Refresh',
      tabInspector: 'Inspector',
      tabStudio: 'Demo Studio',
      tabMacros: 'Macros v2',
      tabAudit: 'Safety Audit',
      tabActions: 'Quick Tasks',
      winTitle: 'Visible Desktop Windows',
      scanWindows: 'Scan Windows',
      clickScanHint: 'Click "Scan Windows" to list visible desktop windows without stealing focus.',
      inspectTitle: 'Background PrintWindow & UIA Tree',
      somGrid: 'SoM Grid',
      inspectBtn: 'Capture',
      saveKeyframe: 'Save Keyframe PNG',
      recordThisWin: 'Record Window',
      sendToChat: 'Send to Chat',
      studioTitle: 'Demo Studio · Background Window Recorder & Keyframes',
      useWsDir: 'Use workspace docs/screenshots',
      recStart: 'Start Recording',
      recStop: 'Stop & Export',
      markKf: 'Mark Keyframe',
      previewAssets: 'Exported Assets Preview',
      copyMd: 'Copy Markdown',
      openFolder: 'Open Folder',
      recHistory: 'Recording History',
      macroTitle: 'Saved Macro v2 Playbooks',
      reloadMacros: 'Reload',
      dryRun: 'Dry-Run',
      execMacro: 'Execute',
      delMacro: 'Delete',
      kpiTotal: 'Total',
      kpiOk: 'Succeeded',
      kpiErr: 'Blocked/Err',
      auditTitle: 'JSONL Audit Log',
      policyTitle: 'Active Safety Guardrails',
      quickTitle: 'Quick Desktop Tasks',
      quickDesc: 'Send a desktop observation, recording, or automation prompt to the current conversation.',
    },
  };

  let lang = 'zh';
  let selectedHandle = null;
  let selectedWindowTitle = '';
  let selectedWindowProc = '';
  let lastInspectData = null;
  let lastMacros = [];
  let selectedMacro = null;
  let lastAudit = null;
  let lastSession = null;
  let recPollTimer = null;
  let auditPollTimer = null;

  const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  function showBanner(text, kind = 'info') {
    const el = document.getElementById('banner');
    if (!text) { el.className = 'status-banner'; el.textContent = ''; return; }
    el.className = 'status-banner show ' + kind;
    el.textContent = text;
  }

  async function apiPost(path, payload = {}) {
    const params = new URLSearchParams(window.location.search || '');
    const token = params.get('token') || '';
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers['X-Sidecar-Token'] = token;
    const fetcher = (window.sidecar && typeof window.sidecar.fetch === 'function')
      ? window.sidecar.fetch
      : (u, o) => fetch(u, o);
    const res = await fetcher(path, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return await res.json();
  }

  function applyLang() {
    const dict = I18N[lang];
    document.querySelectorAll('[data-i18n]').forEach(el => {
      const k = el.getAttribute('data-i18n');
      if (dict[k]) el.textContent = dict[k];
    });
  }

  function switchTab(target) {
    document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.getAttribute('data-tab') === target));
    document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + target));
    if (target === 'studio') void refreshRecordings();
    if (target === 'macros') void loadMacros();
    if (target === 'audit') void loadAudit();
  }

  function updateStudioTargetLabel() {
    const el = document.getElementById('studioTargetInfo');
    if (selectedHandle) {
      el.textContent = '已锁定录制窗口：' + (selectedWindowTitle || selectedWindowProc) + ' (hwnd=' + selectedHandle + ')';
    } else {
      el.textContent = '当前录制目标：前台活跃窗口（可在「窗口与透视」中点选任意窗口锁定）';
    }
  }

  async function loadHealth() {
    const pill = document.getElementById('healthPill');
    try {
      const data = await apiPost('/api/health');
      if (!data.ok) {
        pill.className = 'pill err';
        pill.textContent = 'Bridge Error';
        return;
      }
      const b = data.health?.backend || {};
      const ocr = b.ocr_engines?.rapidocr_installed
        ? 'RapidOCR'
        : (b.ocr_engines?.winrt_languages?.length ? 'WinRT' : 'NoOCR');
      const cv = b.vision_template_matching ? 'OpenCV' : 'NoCV';
      pill.className = 'pill ok';
      pill.textContent = (b.platform || 'win') + ' · ' + ocr + ' · ' + cv;
      document.getElementById('policyPre').textContent = JSON.stringify(data.policy || {}, null, 2);

      const rec = data.health?.recording || {};
      const ffPill = document.getElementById('ffmpegPill');
      if (ffPill) {
        ffPill.className = rec.ffmpeg_available ? 'pill ok' : 'pill warn';
        ffPill.textContent = rec.ffmpeg_available ? 'ffmpeg: MP4 Ready' : 'GIF Only (no ffmpeg)';
      }
      syncRecordingBadge(rec);
      syncGhostButton(Boolean(data.health?.ghost_cursor));
      syncHudButton(Boolean(data.health?.hud_overlay));
      syncPolicyEditor(data.policy?.user_policy || null);
    } catch (err) {
      pill.className = 'pill err';
      pill.textContent = err.message || 'Offline';
    }
  }

  function syncHudButton(on) {
    const btn = document.getElementById('btnHudOverlay');
    if (!btn) return;
    btn.textContent = 'HUD: ' + (on ? (lang === 'en' ? 'ON' : '开') : (lang === 'en' ? 'OFF' : '关'));
    btn.className = on ? 'primary sm' : 'sm';
  }

  async function toggleHudOverlay() {
    try {
      const res = await apiPost('/api/hud', { state: 'toggle' });
      if (res.ok) {
        syncHudButton(Boolean(res.hud_overlay));
        showBanner('HUD Overlay: ' + (res.hud_overlay ? 'ON (zero idle CPU)' : 'OFF'), 'ok');
      }
    } catch (err) {
      showBanner('HUD error: ' + err.message, 'err');
    }
  }

  function syncPolicyEditor(up) {
    if (!up) return;
    const chk = document.getElementById('chkPolicyConfirmText');
    const bp = document.getElementById('inpPolicyBlockedProc');
    const kw = document.getElementById('inpPolicyKeywords');
    if (chk) chk.checked = Boolean(up.confirm_text_input);
    if (bp) bp.value = Array.isArray(up.blocked_processes) ? up.blocked_processes.join(', ') : '';
    if (kw) kw.value = Array.isArray(up.sensitive_button_keywords) ? up.sensitive_button_keywords.join(', ') : '';
  }

  async function savePolicyConfig(reset = false) {
    try {
      const payload = reset ? { reset: true } : {
        policy: {
          confirm_text_input: document.getElementById('chkPolicyConfirmText').checked,
          blocked_processes: document.getElementById('inpPolicyBlockedProc').value.split(',').map(s => s.trim()).filter(Boolean),
          sensitive_button_keywords: document.getElementById('inpPolicyKeywords').value.split(',').map(s => s.trim()).filter(Boolean),
        },
      };
      const res = await apiPost('/api/policy/set', payload);
      if (res.ok) {
        syncPolicyEditor(res.policy);
        showBanner(reset ? 'Policy Gate reset to defaults.' : 'Policy Gate saved to ~/.omni-desktop/policy.json.', 'ok');
        await loadHealth();
      } else {
        showBanner('Policy save failed: ' + (res.error || 'unknown'), 'err');
      }
    } catch (err) {
      showBanner('Policy error: ' + err.message, 'err');
    }
  }

  async function compileMacroFromAudit(dryRun) {
    const name = document.getElementById('inpCompileName').value.trim();
    const win = document.getElementById('inpCompileWindow').value.trim();
    if (!dryRun && !name) {
      showBanner('请输入新剧本名称 (字母/数字/下划线/短横线)', 'err');
      return;
    }
    try {
      const res = await apiPost('/api/macro/compile', { name: name || undefined, window: win || undefined, limit: 40, dryRun });
      const pre = document.getElementById('compilePreviewPre');
      if (!res.ok) {
        showBanner('Compile failed: ' + (res.error || 'no replayable entries'), 'err');
        return;
      }
      showBanner(res.result?.message || 'Compiled macro.', 'ok');
      if (dryRun && res.result?.details?.steps) {
        pre.style.display = 'block';
        pre.textContent = res.result.details.steps;
      } else {
        pre.style.display = 'none';
        await loadMacros();
      }
    } catch (err) {
      showBanner('Compile error: ' + err.message, 'err');
    }
  }

  function syncGhostButton(on) {
    const btn = document.getElementById('btnGhostCursor');
    if (!btn) return;
    btn.textContent = (lang === 'en' ? 'Ghost Cursor: ' : '幽灵光标: ') + (on ? (lang === 'en' ? 'ON' : '开') : (lang === 'en' ? 'OFF' : '关'));
    btn.className = on ? 'primary sm' : 'sm';
  }

  async function toggleGhostCursor() {
    try {
      const res = await apiPost('/api/ghost-cursor', { state: 'toggle' });
      if (res.ok) {
        syncGhostButton(Boolean(res.ghost_cursor));
        showBanner('Ghost Cursor: ' + (res.ghost_cursor ? 'ON' : 'OFF'), 'ok');
      }
    } catch (err) {
      showBanner('Ghost Cursor error: ' + err.message, 'err');
    }
  }

  async function runMediaDoctor() {
    try {
      const res = await apiPost('/api/media/doctor');
      const ffPill = document.getElementById('ffmpegPill');
      if (ffPill) {
        ffPill.className = res.ok ? 'pill ok' : 'pill warn';
        ffPill.textContent = res.ok ? ('ffmpeg: ' + (res.h264_encoder || 'ok') + (res.windows_graphics_capture ? ' · WGC' : '')) : 'ffmpeg: check';
      }
      showBanner((res.version || 'FFmpeg') + ' | encoder=' + (res.h264_encoder || 'none') + (res.fixes?.length ? (' | ' + res.fixes[0]) : ''), res.ok ? 'ok' : 'info');
    } catch (err) {
      showBanner('media_doctor error: ' + err.message, 'err');
    }
  }

  function syncRecordingBadge(status) {
    const isRec = Boolean(status && status.recording);
    const topPill = document.getElementById('recTopPill');
    const topText = document.getElementById('recTopText');
    const btnStart = document.getElementById('btnRecStart');
    const btnStop = document.getElementById('btnRecStop');
    const live = document.getElementById('recLiveStatus');

    topPill.style.display = isRec ? 'inline-flex' : 'none';
    btnStart.disabled = isRec;
    btnStop.disabled = !isRec;

    if (isRec) {
      const elapsed = status.elapsed_sec || 0;
      const frames = status.frames_captured || 0;
      topText.textContent = 'REC ' + elapsed + 's';
      live.textContent = 'Recording [' + (status.session_id || '') + '] · ' + elapsed + 's · ' + frames + ' frames · ' + ((status.keyframes || []).length) + ' keyframes';
      if (!recPollTimer) {
        recPollTimer = setInterval(() => void pollRecordStatus(), 1000);
      }
    } else {
      if (recPollTimer) { clearInterval(recPollTimer); recPollTimer = null; }
      if (status && status.status === 'completed' && status.session_id) {
        live.textContent = 'Completed [' + status.session_id + '] · ' + (status.unique_frames || 0) + ' unique frames';
      } else if (!live.textContent) {
        live.textContent = 'Idle · 0 MB Python RAM';
      }
    }
  }

  async function pollRecordStatus() {
    try {
      const st = await apiPost('/api/record/status');
      syncRecordingBadge(st);
      if (!st.recording && st.status === 'completed') {
        await showSessionAssets(st);
        await refreshRecordings();
      }
    } catch {}
  }

  async function scanWindows() {
    const box = document.getElementById('winList');
    box.innerHTML = '<div class="muted">Scanning...</div>';
    try {
      const res = await apiPost('/api/windows');
      if (!res.ok) {
        box.innerHTML = '<div class="muted">' + esc(res.error || 'Failed') + '</div>';
        return;
      }
      const wins = res.windows || [];
      if (!wins.length) {
        box.innerHTML = '<div class="muted">No visible windows found.</div>';
        return;
      }
      box.innerHTML = wins.map(w => {
        const sel = selectedHandle === w.handle ? ' selected' : '';
        const tags = [w.is_foreground ? 'ACTIVE' : '', w.is_minimized ? 'MIN' : ''].filter(Boolean).join(',');
        return '<div class="win-item' + sel + '" data-handle="' + esc(w.handle) + '" data-title="' + esc(w.title) + '" data-proc="' + esc(w.process_name) + '">'
          + '<div style="min-width:0;flex:1;">'
          + '<div class="win-title">' + esc(w.title || w.process_name) + '</div>'
          + '<div class="muted mono">[' + esc(w.ref) + '] ' + esc(w.process_name) + ' · pid=' + esc(w.pid) + ' · hwnd=' + esc(w.handle) + '</div>'
          + '</div>'
          + (tags ? '<span class="pill info">' + esc(tags) + '</span>' : '')
          + '</div>';
      }).join('');

      box.querySelectorAll('.win-item').forEach(row => {
        row.addEventListener('click', () => {
          selectedHandle = Number(row.getAttribute('data-handle'));
          selectedWindowTitle = row.getAttribute('data-title') || '';
          selectedWindowProc = row.getAttribute('data-proc') || '';
          box.querySelectorAll('.win-item').forEach(x => x.classList.remove('selected'));
          row.classList.add('selected');
          updateStudioTargetLabel();
          void runInspect();
        });
      });
    } catch (err) {
      box.innerHTML = '<div class="muted">' + esc(err.message) + '</div>';
    }
  }

  function renderElements() {
    const elList = document.getElementById('elList');
    const q = (document.getElementById('inpFilterEl').value || '').trim().toLowerCase();
    const els = lastInspectData?.elements || [];
    const ocr = lastInspectData?.ocr_items || [];
    const filteredEls = q
      ? els.filter(e => (e.name + ' ' + e.control_type + ' ' + e.ref).toLowerCase().includes(q))
      : els;
    const filteredOcr = q
      ? ocr.filter(o => (o.text + ' ' + o.ref).toLowerCase().includes(q))
      : ocr;

    const html = [];
    for (const e of filteredEls.slice(0, 80)) {
      const label = e.name || e.automation_id || '(unnamed)';
      html.push('<div class="el-item clickable" data-kind="uia" data-name="' + esc(label) + '" data-type="' + esc(e.control_type) + '">'
        + '<div style="min-width:0;flex:1;"><span class="mono">[' + esc(e.ref) + ']</span> '
        + '<span class="pill">' + esc(e.control_type) + '</span> '
        + '<span>' + esc(label) + '</span></div>'
        + '<span class="muted mono">(' + esc(e.rect?.x) + ',' + esc(e.rect?.y) + ')</span>'
        + '</div>');
    }
    for (const o of filteredOcr.slice(0, 40)) {
      html.push('<div class="el-item clickable" data-kind="ocr" data-name="' + esc(o.text) + '">'
        + '<div style="min-width:0;flex:1;"><span class="mono">[' + esc(o.ref) + ']</span> '
        + '<span class="pill info">OCR</span> '
        + '<span>' + esc(o.text) + '</span></div>'
        + '<span class="muted mono">(' + esc(o.rect?.x) + ',' + esc(o.rect?.y) + ')</span>'
        + '</div>');
    }
    elList.innerHTML = html.length ? html.join('') : '<div class="muted">No matching UIA/OCR items.</div>';

    elList.querySelectorAll('.el-item.clickable').forEach(row => {
      row.addEventListener('click', async () => {
        const winArg = selectedWindowProc || selectedWindowTitle || (selectedHandle ? String(selectedHandle) : '');
        const query = row.getAttribute('data-name') || '';
        const ctype = row.getAttribute('data-type') || '';
        const snippet = 'desktop_act(action="find_and_act", window=' + JSON.stringify(winArg)
          + ', query=' + JSON.stringify(query)
          + (ctype ? (', control_type=' + JSON.stringify(ctype)) : '')
          + ', sub_action="click", observe_after="diff")';
        if (navigator.clipboard) {
          await navigator.clipboard.writeText(snippet);
          showBanner('Copied action snippet: ' + snippet, 'ok');
        }
      });
    });
  }

  async function runInspect() {
    const meta = document.getElementById('inspectMeta');
    const previewBox = document.getElementById('previewBox');
    const previewImg = document.getElementById('previewImg');
    const filterRow = document.getElementById('elementFilterRow');
    const mode = document.getElementById('selMode').value;
    const grid = document.getElementById('chkGrid').checked;

    meta.textContent = 'Capturing in background (0 focus steal)...';
    try {
      const res = await apiPost('/api/inspect', {
        handle: selectedHandle,
        mode,
        grid,
        annotate: true,
        maxElements: 80,
      });
      if (!res.ok) {
        meta.textContent = res.error || 'Inspect failed';
        previewBox.style.display = 'none';
        return;
      }
      lastInspectData = res.data || {};
      const w = lastInspectData.window || {};
      meta.textContent = (w.process_name || '') + ' · ' + (lastInspectData.elements?.length || 0) + ' UIA · '
        + (lastInspectData.ocr_items?.length || 0) + ' OCR · ' + (res.duration_ms || 0) + ' ms';
      if (res.image_data_uri) {
        previewImg.src = res.image_data_uri;
        previewBox.style.display = 'block';
      } else {
        previewBox.style.display = 'none';
      }
      filterRow.style.display = 'flex';
      renderElements();
    } catch (err) {
      meta.textContent = err.message;
    }
  }

  async function showSessionAssets(session) {
    lastSession = session;
    const card = document.getElementById('recPreviewCard');
    const gifBox = document.getElementById('recGifBox');
    const gifImg = document.getElementById('recGifImg');
    const meta = document.getElementById('recMetaSummary');
    const thumbs = document.getElementById('recThumbs');
    if (!session) { card.style.display = 'none'; return; }

    card.style.display = 'flex';
    const outputs = session.outputs || {};
    const parts = [];
    if (outputs.gif?.ok) parts.push('GIF: ' + outputs.gif.width + 'x' + outputs.gif.height + ' (' + outputs.gif.size_mb + ' MB, ' + outputs.gif.frames + 'f)');
    if (outputs.mp4?.ok) parts.push('MP4: ' + outputs.mp4.width + 'x' + outputs.mp4.height + ' (' + outputs.mp4.size_mb + ' MB)');
    parts.push('Dir: ' + (session.session_dir || ''));
    meta.textContent = parts.join(' · ');

    if (outputs.gif?.ok && outputs.gif.path) {
      try {
        const asset = await apiPost('/api/record/asset', { path: outputs.gif.path });
        if (asset.ok && asset.data_uri) {
          gifImg.src = asset.data_uri;
          gifBox.style.display = 'block';
        }
      } catch {
        gifBox.style.display = 'none';
      }
    } else {
      gifBox.style.display = 'none';
    }

    const kfs = session.keyframes || [];
    thumbs.innerHTML = '';
    for (const kf of kfs.slice(0, 12)) {
      try {
        const asset = await apiPost('/api/record/asset', { path: kf.path });
        if (asset.ok && asset.data_uri) {
          const div = document.createElement('div');
          div.className = 'thumb-card';
          div.innerHTML = '<img src="' + asset.data_uri + '" alt="' + esc(kf.label) + '" />'
            + '<div class="win-title">' + esc(kf.label || 'keyframe') + '</div>'
            + '<div class="muted mono">' + esc(kf.width + 'x' + kf.height + ' · ' + (kf.size_kb || '') + 'KB') + '</div>';
          thumbs.appendChild(div);
        }
      } catch {}
    }
  }

  async function refreshRecordings() {
    const list = document.getElementById('recSessionsList');
    try {
      const res = await apiPost('/api/recordings');
      if (res.active) syncRecordingBadge(res.active);
      const sessions = res.sessions || [];
      if (!sessions.length) {
        list.innerHTML = '<div class="muted">暂无录制记录，点击上方「开始后台录制」或「截关键图」即可生成。</div>';
        return;
      }
      list.innerHTML = sessions.map((s, idx) => {
        const gifMb = s.outputs?.gif?.ok ? ('GIF ' + s.outputs.gif.size_mb + 'MB') : '';
        const mp4Mb = s.outputs?.mp4?.ok ? ('MP4 ' + s.outputs.mp4.size_mb + 'MB') : '';
        const kfc = (s.keyframes || []).length ? ((s.keyframes.length) + ' PNG') : '';
        const badge = [gifMb, mp4Mb, kfc].filter(Boolean).join(' · ') || s.status;
        return '<div class="win-item" data-sidx="' + idx + '">'
          + '<div style="min-width:0;flex:1;"><div class="win-title">' + esc(s.session_id) + '</div>'
          + '<div class="muted mono">' + esc(s.window || '') + ' · ' + esc(s.elapsed_sec || 0) + 's</div></div>'
          + '<span class="pill info">' + esc(badge) + '</span>'
          + '</div>';
      }).join('');
      list.querySelectorAll('.win-item').forEach(el => {
        el.addEventListener('click', () => {
          const idx = Number(el.getAttribute('data-sidx'));
          void showSessionAssets(sessions[idx]);
        });
      });
    } catch (err) {
      list.innerHTML = '<div class="muted">' + esc(err.message) + '</div>';
    }
  }

  async function startRecording() {
    try {
      const payload = {
        handle: selectedHandle,
        name: document.getElementById('inpRecName').value.trim() || 'demo',
        format: document.getElementById('selRecFormat').value,
        fps: Number(document.getElementById('selRecFps').value),
        maxWidth: Number(document.getElementById('selRecWidth').value),
        capture: document.getElementById('selRecCapture').value,
        presets: document.getElementById('selRecPreset').value,
        overlay: document.getElementById('chkRecOverlay').checked,
        zoom: document.getElementById('chkRecZoom').checked,
        outputDir: document.getElementById('inpRecDir').value.trim(),
      };
      const res = await apiPost('/api/record/start', payload);
      if (!res.ok) {
        showBanner('Start recording failed: ' + (res.error || 'unknown'), 'err');
        return;
      }
      showBanner('Recording started: ' + res.session_id, 'ok');
      syncRecordingBadge({ recording: true, session_id: res.session_id, elapsed_sec: 0, frames_captured: 0, keyframes: [] });
    } catch (err) {
      showBanner('Recording error: ' + err.message, 'err');
    }
  }

  async function stopRecording() {
    showBanner('Stopping & encoding GIF/MP4...', 'info');
    try {
      const res = await apiPost('/api/record/stop');
      syncRecordingBadge(res);
      if (res.ok) {
        showBanner('Demo exported to ' + (res.session_dir || ''), 'ok');
        await showSessionAssets(res);
        await refreshRecordings();
      } else {
        showBanner('Stop failed: ' + (res.error || 'unknown'), 'err');
      }
    } catch (err) {
      showBanner('Stop error: ' + err.message, 'err');
    }
  }

  async function captureKeyframe(fromInspector = false) {
    const label = fromInspector
      ? (selectedWindowProc || 'snapshot')
      : (document.getElementById('inpKfLabel').value.trim() || 'keyframe');
    const caption = !fromInspector && document.getElementById('chkKfCaption').checked;
    const grid = fromInspector && document.getElementById('chkGrid').checked;
    const outputDir = document.getElementById('inpRecDir').value.trim();
    try {
      const res = await apiPost('/api/record/keyframe', {
        handle: selectedHandle,
        label,
        caption,
        grid,
        outputDir,
      });
      if (res.ok && res.keyframe) {
        showBanner('Saved keyframe PNG: ' + res.keyframe.path, 'ok');
        await refreshRecordings();
      } else {
        showBanner('Keyframe failed: ' + (res.error || 'unknown'), 'err');
      }
    } catch (err) {
      showBanner('Keyframe error: ' + err.message, 'err');
    }
  }

  async function useWorkspaceScreenshotsDir() {
    try {
      if (window.sidecar && typeof window.sidecar.getWorkspaceUris === 'function') {
        const uris = await window.sidecar.getWorkspaceUris();
        if (uris && uris.length > 0) {
          let p = decodeURIComponent(uris[0]);
          if (p.toLowerCase().startsWith('file:///')) p = p.slice(8);
          else if (p.toLowerCase().startsWith('file://')) p = p.slice(7);
          if (/^[a-zA-Z]:/.test(p)) p = p.split('/').join('\\\\');
          document.getElementById('inpRecDir').value = p + (p.endsWith('\\\\') ? '' : '\\\\') + 'docs\\\\screenshots';
          showBanner('Output directory set to active workspace docs/screenshots', 'ok');
          return;
        }
      }
      showBanner('No active workspace URI detected; using default ~/.omni-desktop/recordings.', 'info');
    } catch (err) {
      showBanner('Workspace lookup failed: ' + err.message, 'err');
    }
  }

  function renderSelectedMacro(m) {
    selectedMacro = m;
    const card = document.getElementById('macroDetailCard');
    if (!m) { card.style.display = 'none'; return; }
    card.style.display = 'flex';
    document.getElementById('macroSelectedName').textContent = m.name;
    const varsBox = document.getElementById('macroVarsBox');
    varsBox.innerHTML = (m.params || []).map(p =>
      '<label class="row" style="gap:4px;"><span class="mono">' + esc(p) + '</span>'
      + '<input type="text" class="macro-var" data-var="' + esc(p) + '" placeholder="value" /></label>'
    ).join('');
    document.getElementById('macroStepsPre').textContent = JSON.stringify(m.steps || [], null, 2);
  }

  async function loadMacros() {
    const list = document.getElementById('macroList');
    try {
      const res = await apiPost('/api/macros');
      lastMacros = res.macros || [];
      document.getElementById('macroDirText').textContent = res.macro_dir || '';
      if (!lastMacros.length) {
        list.innerHTML = '<div class="muted">No saved Macro v2 playbooks yet.</div>';
        renderSelectedMacro(null);
        return;
      }
      list.innerHTML = lastMacros.map((m, idx) =>
        '<div class="win-item" data-midx="' + idx + '">'
        + '<div><div class="win-title">' + esc(m.name) + '</div>'
        + '<div class="muted">' + esc(m.description || (m.step_count + ' steps')) + '</div></div>'
        + '<span class="pill">' + esc(m.step_count) + ' steps</span>'
        + '</div>'
      ).join('');
      list.querySelectorAll('.win-item').forEach(el => {
        el.addEventListener('click', () => {
          const idx = Number(el.getAttribute('data-midx'));
          renderSelectedMacro(lastMacros[idx]);
        });
      });
    } catch (err) {
      list.innerHTML = '<div class="muted">' + esc(err.message) + '</div>';
    }
  }

  async function runSelectedMacro(execute) {
    if (!selectedMacro) return;
    if (execute && !window.confirm('Execute Macro "' + selectedMacro.name + '" on the live desktop?')) return;
    const vars = {};
    document.querySelectorAll('.macro-var').forEach(inp => {
      vars[inp.getAttribute('data-var')] = inp.value;
    });
    try {
      const res = await apiPost('/api/macro/run', { name: selectedMacro.name, vars, execute });
      showBanner(res.ok ? ((execute ? 'Executed: ' : 'Dry-Run OK: ') + selectedMacro.name) : ('Macro failed: ' + (res.error || 'unknown')), res.ok ? 'ok' : 'err');
    } catch (err) {
      showBanner('Macro error: ' + err.message, 'err');
    }
  }

  async function deleteSelectedMacro() {
    if (!selectedMacro) return;
    if (!window.confirm('Delete Macro "' + selectedMacro.name + '"?')) return;
    try {
      const res = await apiPost('/api/macro/delete', { name: selectedMacro.name });
      if (res.ok) {
        showBanner('Deleted macro: ' + selectedMacro.name, 'ok');
        selectedMacro = null;
        await loadMacros();
      } else {
        showBanner('Delete failed: ' + (res.error || 'unknown'), 'err');
      }
    } catch (err) {
      showBanner('Delete error: ' + err.message, 'err');
    }
  }

  function renderAudit() {
    const box = document.getElementById('auditList');
    if (!lastAudit) return;
    document.getElementById('kpiTotal').textContent = String(lastAudit.total || 0);
    document.getElementById('kpiOk').textContent = String(lastAudit.ok_count || 0);
    document.getElementById('kpiErr').textContent = String(lastAudit.error_count || 0);
    document.getElementById('auditLogPath').textContent = lastAudit.log_path || '';

    const mode = document.getElementById('selAuditFilter').value;
    const rows = (lastAudit.recent || []).filter(r => {
      if (mode === 'ok') return r.ok === true;
      if (mode === 'err') return r.ok === false;
      return true;
    });
    if (!rows.length) {
      box.innerHTML = '<div class="muted">No audit entries matching filter.</div>';
      return;
    }
    box.innerHTML = rows.map(r => {
      const badge = r.ok ? '<span class="pill ok">OK</span>' : '<span class="pill err">' + esc(r.error_code || 'ERR') + '</span>';
      const extraBadges = (r.dry_run ? ' <span class="pill info">DRY-RUN</span>' : '')
        + (r.healed_via ? ' <span class="pill warn">HEALED:' + esc(r.healed_via) + '</span>' : '');
      const detail = [r.window, r.target, r.delivery && r.delivery !== 'none' ? r.delivery : '', r.text_chars ? ('chars=' + r.text_chars) : ''].filter(Boolean).join(' · ');
      return '<div class="el-item">'
        + '<div style="min-width:0;flex:1;">' + badge + extraBadges + ' <span class="mono">' + esc(r.tool + '.' + r.action) + '</span> '
        + '<span class="muted">' + esc(detail) + '</span></div>'
        + '<span class="muted mono">' + esc(r.duration_ms ? r.duration_ms + 'ms' : '') + '</span>'
        + '</div>';
    }).join('');
  }

  async function loadAudit() {
    try {
      lastAudit = await apiPost('/api/audit', { limit: 60 });
      renderAudit();
    } catch (err) {
      document.getElementById('auditList').innerHTML = '<div class="muted">' + esc(err.message) + '</div>';
    }
  }

  async function sendPromptToAgent(prompt) {
    try {
      if (window.sidecar?.agent) {
        if (window.sidecar.conversationId) {
          await window.sidecar.agent.sendMessage(prompt, window.sidecar.conversationId);
        } else {
          await window.sidecar.agent.startConversation(prompt, 'Omni Desktop Task');
        }
        showBanner('Sent prompt to Antigravity conversation.', 'ok');
        return;
      }
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(prompt);
        showBanner('Copied prompt to clipboard.', 'info');
      }
    } catch (err) {
      showBanner('Send failed: ' + err.message, 'err');
    }
  }

  function renderQuickPrompts() {
    const items = [
      {
        title: '自动演示并录制 GitHub Demo (GIF + MP4 + 关键图)',
        prompt: '请用 agy-omni-desktop 的 record_start 后台录制目标窗口，演示核心交互流程并用 record_keyframe 标记关键步骤截图，完成后调用 record_stop 导出 GIF/MP4 与 Markdown 片段。',
      },
      {
        title: '扫描全部桌面窗口并汇报状态',
        prompt: '使用 agy-omni-desktop 的 desktop_observe(mode="windows") 列出当前桌面窗口，并总结正在运行的程序。',
      },
      {
        title: '后台零抢焦查看指定窗口（UIA + OCR）',
        prompt: '请调用 desktop_observe(mode="hybrid", background_capture=true, grid=true) 在不抢占焦点的情况下查看目标窗口内容，并列出可点击控件。',
      },
      {
        title: '检查安全审计与护栏策略',
        prompt: '调用 desktop_status(command="audit") 和 desktop_status(command="policy") 检查近期桌面操作审计记录与安全护栏配置。',
      },
    ];
    const box = document.getElementById('quickPromptsList');
    box.innerHTML = items.map((it, idx) =>
      '<div class="win-item" data-qidx="' + idx + '">'
      + '<div><div class="win-title">' + esc(it.title) + '</div>'
      + '<div class="muted">' + esc(it.prompt) + '</div></div>'
      + '<button class="primary sm">Send</button>'
      + '</div>'
    ).join('');
    box.querySelectorAll('.win-item').forEach(el => {
      el.addEventListener('click', () => {
        const idx = Number(el.getAttribute('data-qidx'));
        void sendPromptToAgent(items[idx].prompt);
      });
    });
  }

  document.querySelectorAll('.tab').forEach(btn => {
    btn.addEventListener('click', () => switchTab(btn.getAttribute('data-tab')));
  });
  document.getElementById('btnHudOverlay').addEventListener('click', () => void toggleHudOverlay());
  document.getElementById('btnGhostCursor').addEventListener('click', () => void toggleGhostCursor());
  document.getElementById('btnCompilePreview').addEventListener('click', () => void compileMacroFromAudit(true));
  document.getElementById('btnCompileSave').addEventListener('click', () => void compileMacroFromAudit(false));
  document.getElementById('btnPolicySave').addEventListener('click', () => void savePolicyConfig(false));
  document.getElementById('btnPolicyReset').addEventListener('click', () => void savePolicyConfig(true));
  document.getElementById('ffmpegPill').addEventListener('click', () => void runMediaDoctor());
  document.getElementById('btnLang').addEventListener('click', () => { lang = lang === 'zh' ? 'en' : 'zh'; applyLang(); });
  document.getElementById('btnRefreshAll').addEventListener('click', () => { void loadHealth(); void loadAudit(); void loadMacros(); void refreshRecordings(); });
  document.getElementById('btnScanWindows').addEventListener('click', () => void scanWindows());
  document.getElementById('btnInspect').addEventListener('click', () => void runInspect());
  document.getElementById('btnQuickKeyframe').addEventListener('click', () => void captureKeyframe(true));
  document.getElementById('btnGoRecordWin').addEventListener('click', () => { updateStudioTargetLabel(); switchTab('studio'); });
  document.getElementById('inpFilterEl').addEventListener('input', renderElements);
  document.getElementById('btnSendInspectToChat').addEventListener('click', () => {
    const winLabel = selectedWindowTitle || (selectedHandle ? ('hwnd=' + selectedHandle) : 'active window');
    const prompt = '我已经用 Omni Desktop Sidecar 抓取了窗口「' + winLabel + '」，请用 desktop_observe(window=' + JSON.stringify(selectedHandle || winLabel) + ', mode="hybrid") 接手后续桌面操作。';
    void sendPromptToAgent(prompt);
  });

  document.getElementById('btnRecStart').addEventListener('click', () => void startRecording());
  document.getElementById('btnRecStop').addEventListener('click', () => void stopRecording());
  document.getElementById('btnRecKeyframe').addEventListener('click', () => void captureKeyframe(false));
  document.getElementById('btnUseWorkspaceDir').addEventListener('click', () => void useWorkspaceScreenshotsDir());
  document.getElementById('btnLoadRecordings').addEventListener('click', () => void refreshRecordings());
  document.getElementById('btnOpenRecFolder').addEventListener('click', async () => {
    if (!lastSession?.session_dir) return;
    await apiPost('/api/record/open-folder', { path: lastSession.session_dir });
  });
  document.getElementById('btnCopyMarkdown').addEventListener('click', async () => {
    if (!lastSession) return;
    const lines = [];
    if (lastSession.outputs?.gif?.ok) {
      const name = String(lastSession.outputs.gif.path).split(/[\\\\/]/).pop();
      lines.push('![Demo](' + name + ')');
    }
    for (const kf of (lastSession.keyframes || [])) {
      const name = String(kf.path).split(/[\\\\/]/).pop();
      lines.push('![' + (kf.label || name) + '](' + name + ')');
    }
    const text = lines.join('\\n');
    if (text && navigator.clipboard) {
      await navigator.clipboard.writeText(text);
      showBanner('Copied Markdown snippet to clipboard.', 'ok');
    }
  });

  document.getElementById('btnLoadMacros').addEventListener('click', () => void loadMacros());
  document.getElementById('btnMacroDryRun').addEventListener('click', () => void runSelectedMacro(false));
  document.getElementById('btnMacroExecute').addEventListener('click', () => void runSelectedMacro(true));
  document.getElementById('btnMacroDelete').addEventListener('click', () => void deleteSelectedMacro());
  document.getElementById('btnLoadAudit').addEventListener('click', () => void loadAudit());
  document.getElementById('selAuditFilter').addEventListener('change', renderAudit);
  document.getElementById('chkAuditAuto').addEventListener('change', ev => {
    if (ev.target.checked) {
      void loadAudit();
      if (!auditPollTimer) auditPollTimer = setInterval(() => void loadAudit(), 3000);
    } else if (auditPollTimer) {
      clearInterval(auditPollTimer);
      auditPollTimer = null;
    }
  });

  applyLang();
  renderQuickPrompts();
  updateStudioTargetLabel();
  void loadHealth();
})();
</script>
</body>
</html>
`;
}
