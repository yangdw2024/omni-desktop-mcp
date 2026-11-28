$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq "IAsyncOperation``1"
})[0]

function Await-Op($op, $resultType) {
    $method = $asTaskGeneric.MakeGenericMethod($resultType)
    $task = $method.Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}

$engines = @{}
$availLangs = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })

function Get-OcrEngine([string]$langTag) {
    if ([string]::IsNullOrWhiteSpace($langTag) -or $langTag -eq "auto") {
        if ($availLangs -contains "zh-Hans-CN") { $langTag = "zh-Hans-CN" }
        elseif ($availLangs -contains "en-US") { $langTag = "en-US" }
        elseif ($availLangs.Count -gt 0) { $langTag = $availLangs[0] }
    }
    if (-not $engines.ContainsKey($langTag)) {
        $lang = [Windows.Globalization.Language]::new($langTag)
        $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
        if ($null -eq $eng) {
            $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
        }
        $engines[$langTag] = $eng
    }
    return $engines[$langTag]
}

Write-Output (ConvertTo-Json -InputObject @{ ready = $true; languages = $availLangs } -Compress)

while ($true) {
    $raw = [Console]::In.ReadLine()
    if ($null -eq $raw) { break }
    $raw = $raw.Trim()
    if ([string]::IsNullOrEmpty($raw)) { continue }
    try {
        $req = ConvertFrom-Json -InputObject $raw
        if ($req.cmd -eq "quit") { break }
        $imgPath = [string]$req.path
        $langTag = if ($req.lang) { [string]$req.lang } else { "auto" }

        $file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
        $stream = Await-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $engine = Get-OcrEngine $langTag
            if ($null -eq $engine) {
                throw "No WinRT OcrEngine available"
            }
            $res = Await-Op ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            $lines = New-Object System.Collections.ArrayList
            foreach ($line in $res.Lines) {
                $x1 = 999999.0; $y1 = 999999.0; $x2 = 0.0; $y2 = 0.0
                foreach ($w in $line.Words) {
                    $r = $w.BoundingRect
                    if ($r.X -lt $x1) { $x1 = $r.X }
                    if ($r.Y -lt $y1) { $y1 = $r.Y }
                    if (($r.X + $r.Width) -gt $x2) { $x2 = $r.X + $r.Width }
                    if (($r.Y + $r.Height) -gt $y2) { $y2 = $r.Y + $r.Height }
                }
                if ($x2 -gt $x1 -and $y2 -gt $y1) {
                    [void]$lines.Add(@{
                        text = [string]$line.Text
                        x = [int][Math]::Floor($x1)
                        y = [int][Math]::Floor($y1)
                        w = [int][Math]::Ceiling($x2 - $x1)
                        h = [int][Math]::Ceiling($y2 - $y1)
                    })
                }
            }
            Write-Output (ConvertTo-Json -InputObject @{ ok = $true; lines = @($lines) } -Compress)
        } finally {
            $stream.Dispose()
        }
    } catch {
        Write-Output (ConvertTo-Json -InputObject @{ ok = $false; error = $_.Exception.Message } -Compress)
    }
}
