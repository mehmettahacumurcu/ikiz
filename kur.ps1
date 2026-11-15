# ikiz kurulumu: bağımlılıklar, config, Claude MCP kaydı, güvenlik duvarı, açılışta başlatma.
#   İlk PC:   powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC2   (-Ad boşsa bilgisayar adı kullanılır)
#   Diğer PC: powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC1 -Eslestir <ilk PC'nin IP'si>
# Not: Windows PowerShell 5.1 bu dosyayı ancak UTF-8 BOM ile doğru okur; BOM'u silme.
param(
    [string]$Ad = $env:COMPUTERNAME,
    [string]$Token = '',
    [string]$Esler = '',
    [string]$Eslestir = '',
    [switch]$AcilistaBaslatma,
    [switch]$McpYok
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot  # git klonu olması gerekmez; zip ile açılmış klasörde de çalışır

function Assert-Ok($what) {
    if ($LASTEXITCODE -ne 0) { throw "$what başarısız oldu (çıkış kodu $LASTEXITCODE). Yukarıdaki hatayı kontrol et." }
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host '> uv kuruluyor (astral.sh)'
    powershell -ExecutionPolicy Bypass -c 'irm https://astral.sh/uv/install.ps1 | iex'
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host '> Python bağımlılıkları'
uv sync -p 3.12 --quiet
Assert-Ok 'uv sync'

Write-Host "> config.json ve Claude MCP kaydı (PC adı: $Ad)"
# Windows PowerShell drops empty-string arguments to native programs, so only pass what is set
$kurArgs = @('--ad', $Ad)
if ($Esler) { $kurArgs += @('--esler', $Esler) }
if ($Token) { $kurArgs += @('--token', $Token) }
if ($Eslestir) { $kurArgs += @('--eslestir', $Eslestir) }
if ($McpYok) { $kurArgs += '--mcp-yok' }
uv run python -m ikiz.kur @kurArgs
Assert-Ok 'Ayar/eşleştirme'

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

$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt $deadline -and -not (Get-NetTCPConnection -LocalPort 7777 -State Listen -ErrorAction SilentlyContinue)) {
    Start-Sleep 1
}
if (Get-NetTCPConnection -LocalPort 7777 -State Listen -ErrorAction SilentlyContinue) {
    Start-Process 'http://localhost:7777'
    Write-Host 'Tamam. Claude oturumlarını yeniden başlatınca tek ikiz MCP sunucusu görünür. Her PC''de bir kez: claude auth login'
} else {
    Write-Host '! ikiz 45 saniyede açılmadı. Hata kaydı:' -ForegroundColor Red
    Get-Content (Join-Path $PSScriptRoot 'logs\agent.log') -Tail 30 -ErrorAction SilentlyContinue
}
