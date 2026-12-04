param(
    [Parameter(Mandatory = $false)]
    [ValidateSet('install', 'uninstall')]
    [string]$Action = 'install',
    [string]$PythonPath = '',
    [string]$PluginsDirectory = (Join-Path $env:USERPROFILE '.gemini\config\plugins')
)

$ErrorActionPreference = 'Stop'

function Write-Bilingual([string]$English, [string]$Chinese) {
    Write-Host "[English] $English"
    Write-Host "[中文]    $Chinese"
}

function Test-PythonOmniDesktop([string]$CandidateExe, [string]$RepoRoot) {
    if (-not $CandidateExe) { return $null }
    try {
        $resolved = (Get-Command $CandidateExe -ErrorAction Stop).Source
    } catch {
        if (-not (Test-Path -LiteralPath $CandidateExe)) { return $null }
        $resolved = (Resolve-Path -LiteralPath $CandidateExe).Path
    }
    if (-not $resolved) { return $null }

    # 1. Prefer an environment where omni_desktop_mcp.sidecar_bridge is already installed
    # Run from TEMP so the repo CWD never falsely satisfies the import check.
    $prevPyPath = $env:PYTHONPATH
    $prevEap = $ErrorActionPreference
    Push-Location $env:TEMP
    try {
        $ErrorActionPreference = 'Continue'
        $env:PYTHONPATH = ''
        $null = & $resolved -c "import omni_desktop_mcp.sidecar_bridge" 2>&1
        if ($LASTEXITCODE -eq 0) {
            return [pscustomobject]@{ Command = $resolved; PythonPath = '' }
        }
        # 2. If running from a local git checkout, verify source import with repo root on PYTHONPATH
        if ($RepoRoot -and (Test-Path -LiteralPath (Join-Path $RepoRoot 'omni_desktop_mcp\sidecar_bridge.py'))) {
            $env:PYTHONPATH = $RepoRoot
            $null = & $resolved -c "import omni_desktop_mcp.sidecar_bridge" 2>&1
            if ($LASTEXITCODE -eq 0) {
                return [pscustomobject]@{ Command = $resolved; PythonPath = $RepoRoot }
            }
        }
    } finally {
        $ErrorActionPreference = $prevEap
        Pop-Location
        $env:PYTHONPATH = $prevPyPath
    }
    return $null
}

function Resolve-OmniPython([string]$ExplicitPython, [string]$RepoRoot) {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($ExplicitPython) { $candidates.Add($ExplicitPython) }
    if ($env:OMNI_DESKTOP_PYTHON) { $candidates.Add($env:OMNI_DESKTOP_PYTHON) }
    if ($env:VIRTUAL_ENV) {
        $candidates.Add((Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe'))
        $candidates.Add((Join-Path $env:VIRTUAL_ENV 'bin\python'))
    }
    if ($env:CONDA_PREFIX) {
        $candidates.Add((Join-Path $env:CONDA_PREFIX 'python.exe'))
    }
    $candidates.Add('python')
    $candidates.Add('python3')

    # Also check py -3 launcher on Windows if available
    try {
        $py3Exe = & py -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $py3Exe) {
            $candidates.Add($py3Exe.Trim())
        }
    } catch {}

    $seen = @{}
    foreach ($cand in $candidates) {
        $key = $cand.Trim().ToLowerInvariant()
        if (-not $key -or $seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $hit = Test-PythonOmniDesktop -CandidateExe $cand -RepoRoot $RepoRoot
        if ($hit) { return $hit }
    }
    return $null
}

$pluginRoot = [IO.Path]::GetFullPath($PluginsDirectory).TrimEnd('\', '/')
$destination = [IO.Path]::GetFullPath((Join-Path $pluginRoot 'agy-omni-desktop'))

if ((Split-Path -Parent $destination) -ne $pluginRoot -or (Split-Path -Leaf $destination) -ne 'agy-omni-desktop') {
    throw "Invalid plugin destination: $destination"
}
if ((Test-Path -LiteralPath $destination) -and ((Get-Item -LiteralPath $destination -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw "Plugin destination is a symlink/junction. Remove it manually first: $destination"
}

if ($Action -eq 'uninstall') {
    if (Test-Path -LiteralPath $destination) {
        Remove-Item -LiteralPath $destination -Recurse -Force
        Write-Bilingual "Removed agy-omni-desktop from $destination" "已从 $destination 卸载 agy-omni-desktop"
    } else {
        Write-Bilingual "Not installed: $destination" "尚未安装：$destination"
    }
    exit 0
}

$source = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'agy-omni-desktop')).Path
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not (Test-Path -LiteralPath (Join-Path $source 'plugin.json'))) {
    throw "Source plugin manifest missing: $source\plugin.json"
}
if ($source -eq $destination) {
    throw 'Source and destination must be different directories.'
}

New-Item -ItemType Directory -Path $destination -Force | Out-Null
& robocopy.exe $source $destination /MIR /XJ /NFL /NDL /NJH /NJS /NP /R:2 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "Plugin copy failed (robocopy exit code $LASTEXITCODE)."
}

$pySpec = Resolve-OmniPython -ExplicitPython $PythonPath -RepoRoot $repoRoot
$installedMcpPath = Join-Path $destination 'mcp_config.json'
if ($pySpec) {
    $mcpObj = Get-Content -LiteralPath $installedMcpPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $srv = $mcpObj.mcpServers.'agy-omni-desktop'
    $srv.command = $pySpec.Command
    if ($pySpec.PythonPath) {
        $srv.env | Add-Member -NotePropertyName PYTHONPATH -NotePropertyValue $pySpec.PythonPath -Force
    }
    [IO.File]::WriteAllText($installedMcpPath, ($mcpObj | ConvertTo-Json -Depth 10) + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
    Write-Bilingual "Bound Python runtime: $($pySpec.Command)" "已绑定 Python 运行环境：$($pySpec.Command)"
} else {
    Write-Bilingual "Warning: could not auto-detect a Python with omni_desktop_mcp. Run: pip install `"omni-desktop-mcp[full]`" then re-run install.bat." "提示：未自动检测到已安装 omni_desktop_mcp 的 Python，请先执行 pip install `"omni-desktop-mcp[full]`" 后重新运行 install.bat。"
}

Write-Bilingual "Installed agy-omni-desktop to $destination. No CDP restart flags required; open the Omni Desktop side panel in Antigravity 2.0." "已成功安装 agy-omni-desktop 到 $destination。无需修改 CDP 启动参数，在 Antigravity 2.0 中启用并打开 Omni Desktop 侧边栏即可使用。"
exit 0
