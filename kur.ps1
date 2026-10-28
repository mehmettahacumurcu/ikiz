# ikiz kurulumu: bağımlılıklar, config, Claude MCP kaydı, güvenlik duvarı, açılışta başlatma.
#   powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC1 -Token <token> -Esler "PC2=http://192.168.1.101:7777"
param(
    [Parameter(Mandatory = $true)][string]$Ad,
    [string]$Token = '',
    [string]$Esler = '',
    [string]$Eslestir = '',
    [switch]$AcilistaBaslatma,
    [switch]$McpYok
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host '> uv kuruluyor (astral.sh)'
    powershell -ExecutionPolicy Bypass -c 'irm https://astral.sh/uv/install.ps1 | iex'
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host '> Python bağımlılıkları'
uv sync -p 3.12 --quiet

Write-Host '> config.json ve Claude MCP kaydı'
$kurArgs = @('--ad', $Ad, '--esler', $Esler)
if ($Token) { $kurArgs += @('--token', $Token) }
if ($Eslestir) { $kurArgs += @('--eslestir', $Eslestir) }
if ($McpYok) { $kurArgs += '--mcp-yok' }
uv run python -m ikiz.kur @kurArgs

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    Write-Host '> Güvenlik duvarı: yerel ağdan 7777 (panel), 7778 (ses), 8080 (LLM), 50052 (GPU RPC), 7779/udp (keşif)'
    Remove-NetFirewallRule -DisplayName 'ikiz', 'ikiz-kesif' -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName 'ikiz' -Direction Inbound -Protocol TCP -LocalPort 7777, 7778, 8080, 50052 `
        -RemoteAddress LocalSubnet -Action Allow -Profile Any | Out-Null
    New-NetFirewallRule -DisplayName 'ikiz-kesif' -Direction Inbound -Protocol UDP -LocalPort 7779 `
        -RemoteAddress LocalSubnet -Action Allow -Profile Any | Out-Null
} else {
    Write-Host '! Yönetici değilsin: güvenlik duvarı kuralı eklenmedi. Windows ilk açılışta sorarsa "İzin ver" de,'
    Write-Host '  ya da bu betiği yönetici PowerShell ile tekrar çalıştır.'
}

$pyw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'ikiz.lnk'
if (-not $AcilistaBaslatma) {
    Write-Host '> Windows açılışında başlatma kısayolu'
    $sh = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
    $sh.TargetPath = $pyw
    $sh.Arguments = '-m ikiz'
    $sh.WorkingDirectory = $PSScriptRoot
    $sh.Save()
}

Write-Host '> ikiz başlatılıyor'
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -match '-m ikiz' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
# the agent must not inherit admin rights from this window: launching via explorer starts it as the normal user
if ($isAdmin -and (Test-Path $lnk)) {
    Start-Process explorer.exe -ArgumentList "`"$lnk`""
} else {
    Start-Process $pyw -ArgumentList '-m', 'ikiz' -WorkingDirectory $PSScriptRoot
}
Start-Sleep 3
Start-Process 'http://localhost:7777'
Write-Host 'Tamam. Claude oturumlarını yeniden başlatınca ikiz-* araçları görünür.'
