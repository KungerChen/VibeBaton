param(
    [string]$Repo = "",
    [int]$Port = 7860,
    [switch]$Browser,
    [switch]$CreateShortcut
)

$ErrorActionPreference = "Stop"

$InstallRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
if ([string]::IsNullOrWhiteSpace($Repo)) {
    $TargetRepo = $InstallRoot
} else {
    $TargetRepo = (Resolve-Path -LiteralPath $Repo).Path
}

function Resolve-StudioPython {
    param([switch]$Windowed)
    $candidates = if ($Windowed) {
        @("pythonw.exe", "python.exe")
    } else {
        @("python.exe")
    }
    foreach ($name in $candidates) {
        $venvCandidate = Join-Path $InstallRoot ".venv\Scripts\$name"
        if (Test-Path -LiteralPath $venvCandidate) {
            return $venvCandidate
        }
    }
    foreach ($name in $candidates) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) {
            return $cmd.Source
        }
    }
    return $null
}

$PythonWExe = Resolve-StudioPython -Windowed
if (-not $PythonWExe) {
    Write-Error "Python 3.11+ was not found. Run .\scripts\install.ps1 first or ensure python is on PATH."
    exit 1
}

if ($CreateShortcut) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shortcutPath = Join-Path $desktop "VibeBaton Studio.lnk"
    $iconPath = Join-Path $InstallRoot "web\public\favicon.ico"
    $launcherEntry = Join-Path $InstallRoot "scripts\launch_studio.pyw"
    $targetArg = if ($TargetRepo.EndsWith('\')) { "$TargetRepo." } else { $TargetRepo }
    $launcherArgs = "`"$launcherEntry`" --repo `"$targetArg`" --port $Port"
    if ($Browser) {
        $launcherArgs += " --browser"
    }

    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $PythonWExe
    $shortcut.Arguments = $launcherArgs
    $shortcut.WorkingDirectory = $InstallRoot
    $shortcut.Description = "Launch VibeBaton Studio (Standalone App Window)"
    if (Test-Path -LiteralPath $iconPath) {
        $shortcut.IconLocation = "$iconPath,0"
    }
    $shortcut.Save()
    Write-Host "[ok] Created Desktop shortcut: $shortcutPath"
    exit 0
}

$srcPath = Join-Path $InstallRoot "src"
if ([string]::IsNullOrWhiteSpace($env:PYTHONPATH)) {
    $env:PYTHONPATH = $srcPath
} elseif (-not ($env:PYTHONPATH -split ";" | Where-Object { $_ -eq $srcPath })) {
    $env:PYTHONPATH = "$srcPath;$($env:PYTHONPATH)"
}
$env:PYTHONUTF8 = "1"

$launcherEntry = Join-Path $InstallRoot "scripts\launch_studio.pyw"
$launcherArgs = @($launcherEntry, "--repo", $TargetRepo, "--port", "$Port")
if ($Browser) {
    $launcherArgs += "--browser"
}

& $PythonWExe @launcherArgs
exit $LASTEXITCODE
