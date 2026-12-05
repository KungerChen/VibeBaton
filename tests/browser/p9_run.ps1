param(
    [Parameter(Mandatory)][string]$Dist,
    [Parameter(Mandatory)][ValidateSet('zh', 'en')][string]$Locale,
    [Parameter(Mandatory)][ValidateSet('light', 'dark')][string]$Theme,
    [Parameter(Mandatory)][ValidateSet('1280x860', '375x812')][string]$Viewport
)

$ErrorActionPreference = 'Stop'
$vbDist = (Resolve-Path -LiteralPath $Dist).Path
$vbRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$vbCase = "$Locale-$Theme-$Viewport"
$vbRunDir = Join-Path ([System.IO.Path]::GetTempPath()) "vibebaton-p9-$vbCase-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Path $vbRunDir | Out-Null
$vbServer = $null
$vbPreviousPythonPath = $env:PYTHONPATH
$vbExitCode = 1
Push-Location -LiteralPath $vbRoot
try {
    $env:PYTHONPATH = Join-Path $vbRoot 'src'
    $vbPython = (Get-Command python -CommandType Application).Source
    $vbArgs = @('-B', '-m', 'tests.browser.p9_fixture', ('"{0}"' -f $vbDist), ('"{0}"' -f $vbRunDir), $Locale)
    $vbServerOptions = @{
        FilePath = $vbPython
        ArgumentList = $vbArgs
        WindowStyle = 'Hidden'
        PassThru = $true
        RedirectStandardOutput = "$vbRunDir/studio.stdout"
        RedirectStandardError = "$vbRunDir/studio.stderr"
    }
    $vbServer = Start-Process @vbServerOptions
    $vbDeadline = (Get-Date).AddSeconds(15)
    while (!(Test-Path -LiteralPath "$vbRunDir/server.json")) {
        if ($vbServer.HasExited -or (Get-Date) -ge $vbDeadline) {
            Get-Content -LiteralPath "$vbRunDir/studio.stderr" -Tail 20
            throw "Studio fixture did not start. Evidence in $vbRunDir"
        }
        Start-Sleep -Milliseconds 200
    }

    node tests/browser/p9_walkthrough.mjs $vbRunDir $Locale $Theme $Viewport
    $vbExitCode = $LASTEXITCODE
} finally {
    if ($vbServer -and !$vbServer.HasExited) {
        Stop-Process -Id $vbServer.Id
    }
    $env:PYTHONPATH = $vbPreviousPythonPath
    Pop-Location
}
exit $vbExitCode
