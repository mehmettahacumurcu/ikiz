# ikiz: birleştirme dalını canlı kuruluma taşır (ses köprüsü + LLM bölümü). Ayrıntı: docs\canliya-tasima.md
# Not: Windows PowerShell 5.1 bu dosyayı ancak UTF-8 BOM ile doğru okur; BOM'u silme.
#
#   hazirlik : (PC2) bundle'dan getir, sapma kontrolü, yedek, numpy, yeni kodun eksik paketleri (uv.lock), yeni kodla
#              loopback duman testi. Canlıya dokunmaz: kurulu paketlere dokunulmaz, yalnızca eksikler eklenir.
#   gecis    : kodu Hedef commit'e alır, ajanı yeniden başlatır, sağlığını bekler; açılmazsa kendiliğinden geri döner.
#   geri     : kodu Eski commit'e döndürür ve ajanı yeniden başlatır.
#   kontrol  : canlı ajanın durumunu yazar.
#
# Örnek (PC1, kendi terminalinden):
#   powershell -ExecutionPolicy Bypass -File .\canliya-tasi.ps1 -Adim hazirlik -Kok C:\ikiz -Hedef <sha>
#   powershell -ExecutionPolicy Bypass -File .\canliya-tasi.ps1 -Adim gecis    -Kok C:\ikiz -Hedef <sha>
# Ajanın kendi içinden (ikiz run_command ile) çalıştırılıyorsa gecis/geri için -Bekci ver: adım, ajan
# kapanınca ölmeyen tek seferlik bir zamanlanmış görevde çalışır; çıktısı <Kok>\logs\tasima.log dosyasındadır.
param(
    [Parameter(Mandatory)] [ValidateSet('hazirlik', 'gecis', 'geri', 'kontrol')] [string]$Adim,
    [Parameter(Mandatory)] [string]$Kok,
    [string]$Hedef = '',
    [string]$Eski = '4bd8d7a',
    [string]$Bundle = '',
    [string]$BundleRef = 'claude/entegrasyon-aab770',
    [int]$Port = 7777,
    [string]$Numpy = '2.5.4',
    [int]$DumanPort = 7795,
    [switch]$Bekci,
    [switch]$Zorla
)
$ErrorActionPreference = 'Stop'
$Kok = (Resolve-Path $Kok).Path
$LogDir = Join-Path $Kok 'logs'
New-Item -ItemType Directory -Force $LogDir | Out-Null
$Log = Join-Path $LogDir 'tasima.log'
# files whose content must equal the old commit before we switch (anything else is local state)
$CodePaths = @('ikiz', 'kur.ps1', 'pyproject.toml', 'uv.lock')

function Say($msg) {
    $line = "{0} [{1}] {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Adim, $msg
    Write-Host $line
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

function Invoke-Git { & git.exe -C $Kok @args; if ($LASTEXITCODE -ne 0) { throw "git $($args -join ' ') başarısız ($LASTEXITCODE)" } }

function Token { (Get-Content (Join-Path $Kok 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json).token }

function Api($path, $method = 'GET', $body = $null, $port = $Port, $token = (Token)) {
    $p = @{ Uri = "http://127.0.0.1:$port$path"; Method = $method; Headers = @{ Authorization = "Bearer $token" }; TimeoutSec = 15 }
    if ($null -ne $body) { $p.Body = ($body | ConvertTo-Json -Compress); $p.ContentType = 'application/json' }
    Invoke-RestMethod @p
}

function Listening($port) { [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) }

function AgentPid { (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1).OwningProcess }

function Healthy($port = $Port, $token = (Token), [switch]$Basic) {
    # full check = the new code answers (audio engine, LLM routes, panel with llm.js); Basic = any version answers
    try {
        $null = Api '/api/status' -port $port -token $token
        if ($Basic) { return $true }
        $a = Api '/api/audio' -port $port -token $token
        $l = Api '/api/llm' -port $port -token $token
        $html = (Invoke-WebRequest "http://127.0.0.1:$port/" -UseBasicParsing -TimeoutSec 10).Content
        return ($null -ne $a.available) -and ($null -ne $l.engine) -and ($html -match 'llm\.js\?v=')
    } catch { return $false }
}

function Drift($commit) {
    # working-tree files that differ from $commit (ignores untracked local state such as config.json)
    $out = @()
    foreach ($f in (& git.exe -C $Kok ls-tree -r --name-only $commit -- @CodePaths)) {
        $p = Join-Path $Kok $f
        if (-not (Test-Path $p)) { $out += "eksik: $f"; continue }
        $h = (& git.exe -C $Kok hash-object -- $p).Trim()
        $t = (& git.exe -C $Kok rev-parse "${commit}:$f").Trim()
        if ($h -ne $t) { $out += "farklı: $f" }
    }
    $out
}

function Start-Agent {
    if (Listening $Port) { return }
    Say "ajan başlatılıyor: $Kok\.venv\Scripts\pythonw.exe -m ikiz"
    Start-Process -FilePath (Join-Path $Kok '.venv\Scripts\pythonw.exe') -ArgumentList '-m', 'ikiz' -WorkingDirectory $Kok
}

function Restart-Agent([switch]$Force) {
    # /api/restart: the agent starts a detached helper that waits for it to exit and starts the (new) code
    $body = @{}; if ($Force) { $body.force = $true }
    try { $null = Api '/api/restart' 'POST' $body; return $true }
    catch {
        $code = $_.Exception.Response.StatusCode.value__
        if ($code -eq 409) { Say "ajan meşgul (409): $($_.ErrorDetails.Message)"; return $false }
        if (-not (Listening $Port)) { Start-Agent; return $true }
        throw
    }
}

function Wait-Healthy($sec = 120, [switch]$Basic, $OldPid = $null) {
    # $OldPid: the agent that was asked to restart; its answers do not count
    $deadline = (Get-Date).AddSeconds($sec)
    Start-Sleep 5
    while ((Get-Date) -lt $deadline) {
        $cur = AgentPid
        if ($cur -and $cur -ne $OldPid -and (Healthy -Basic:$Basic)) { return $true }
        Start-Sleep 3
    }
    return $false
}

function Switch-Code($commit) {
    $branch = (& git.exe -C $Kok rev-parse --abbrev-ref HEAD).Trim()
    if ($branch -ne 'feat/uzak-gelistirme') { throw "beklenen dal feat/uzak-gelistirme, şu an $branch" }
    $head = (& git.exe -C $Kok rev-parse HEAD).Trim()
    & git.exe -C $Kok merge-base --is-ancestor $head $commit
    $ancestor = ($LASTEXITCODE -eq 0)
    $dirty = @(& git.exe -C $Kok status --porcelain --untracked-files=no | ForEach-Object { $_.Substring(3).Trim('"') })
    if ($ancestor -and -not $dirty) { Invoke-Git merge --ff-only $commit }
    else {
        # PC2: HEAD 10eb3b8 + files copied by hand. Code paths were checked by Drift; other local edits would be
        # lost by reset --hard, so only the files hazirlik backs up may be overwritten.
        $safe = '^(ikiz/|kur\.ps1$|pyproject\.toml$|uv\.lock$|README\.md$|\.gitignore$)'
        $risky = @($dirty | Where-Object { $_ -notmatch $safe })
        if ($risky -and -not $Zorla) { throw ("reset --hard şu yerel değişiklikleri silerdi:`n  " + ($risky -join "`n  ")) }
        Invoke-Git reset --hard $commit
    }
    Say "kod: $(& git.exe -C $Kok log --oneline -1)"
}

function Run-Detached {
    # re-run this step as a one-shot scheduled task in the user's session: it survives the agent's exit
    $name = "ikiz-tasima-$Adim"
    $argv = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Adim', $Adim, '-Kok', "`"$Kok`"",
              '-Eski', $Eski, '-Port', $Port, '-Numpy', $Numpy, '-DumanPort', $DumanPort)
    if ($Hedef) { $argv += @('-Hedef', $Hedef) }
    if ($Zorla) { $argv += '-Zorla' }
    $act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ($argv -join ' ') -WorkingDirectory $Kok
    $pr = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive
    Register-ScheduledTask -TaskName $name -Action $act -Principal $pr -Force | Out-Null
    Start-ScheduledTask -TaskName $name
    Say "'$name' görevi başlatıldı; sonuç $Log içinde (görev bitince kendini siler)"
}

# Packages the new code's uv.lock pins that the live venv does not have yet. Only missing ones: an installed package
# is never upgraded or removed here (the running old agent keeps working); version differences are only reported.
function Dep-Plan($proj, $py) {
    $req = & uv export --frozen --no-hashes --no-emit-project --no-dev --no-header --project $proj 2>$null
    if ($LASTEXITCODE -ne 0) { throw "uv export başarısız ($proj): uv.lock pyproject.toml ile uyumlu mu?" }
    $have = @{}
    foreach ($x in (& uv pip list --python $py --format json | ConvertFrom-Json)) {
        $have[($x.name.ToLower() -replace '[_.]', '-')] = $x.version
    }
    $missing = @(); $differ = @()
    foreach ($line in $req) {
        $l = $line.Trim()
        if (-not $l -or $l.StartsWith('#') -or $l.StartsWith('-')) { continue }
        if ($l -notmatch '^([A-Za-z0-9_.\-]+)==([^\s;]+)') { continue }
        $name = $matches[1].ToLower() -replace '[_.]', '-'; $ver = $matches[2]
        if ($l -match ';\s*(.+)$' -and $matches[1] -match "sys_platform\s*!=\s*'win32'|platform_system\s*!=\s*'Windows'") { continue }
        if (-not $have.ContainsKey($name)) { $missing += ($l -split '\s*;')[0] }
        elseif ($have[$name] -ne $ver) { $differ += "$name kurulu $($have[$name]), kilitte $ver" }
    }
    [pscustomobject]@{ Missing = $missing; Differ = $differ }
}

function Cleanup-Task {
    Unregister-ScheduledTask -TaskName "ikiz-tasima-$Adim" -Confirm:$false -ErrorAction SilentlyContinue
}

if ($Bekci -and $Adim -in 'gecis', 'geri') { Run-Detached; exit 0 }

try {
    switch ($Adim) {
        'hazirlik' {
            if (-not $Hedef) { throw '-Hedef (commit) gerekli' }
            if ($Bundle) {
                Invoke-Git bundle verify $Bundle | Out-Null
                Invoke-Git fetch $Bundle "+${BundleRef}:refs/remotes/pc1/entegrasyon"
                Say "bundle getirildi: $(& git.exe -C $Kok log --oneline -1 refs/remotes/pc1/entegrasyon)"
            }
            $Hedef = (& git.exe -C $Kok rev-parse --verify "$Hedef^{commit}").Trim()
            & git.exe -C $Kok merge-base --is-ancestor $Eski $Hedef
            if ($LASTEXITCODE -ne 0) { throw "$Hedef, $Eski commit'ini içermiyor" }
            $d = @(Drift $Eski)
            if ($d) { Say ("UYARI: çalışma ağacı $Eski ile aynı değil:`n  " + ($d -join "`n  ")) } else { Say "kod $Eski ile birebir aynı" }

            $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
            $bak = Join-Path (Split-Path $Kok) "ikiz-yedek-$stamp"
            New-Item -ItemType Directory $bak | Out-Null
            foreach ($f in @('ikiz', 'kur.ps1', 'pyproject.toml', 'uv.lock', 'README.md', '.gitignore', 'config.json', 'chat_pcs.json', 'queue.json')) {
                $p = Join-Path $Kok $f
                if (Test-Path $p) { Copy-Item $p $bak -Recurse }
            }
            Say "yedek: $bak (HEAD $(& git.exe -C $Kok rev-parse --short HEAD))"

            # new dependency of the audio engine; additive, the running (old) agent does not care
            $py = Join-Path $Kok '.venv\Scripts\python.exe'
            & uv pip install --python $py "numpy==$Numpy"
            if ($LASTEXITCODE -ne 0) { throw 'numpy kurulamadı' }
            & $py -c "import numpy; print('numpy', numpy.__version__)"

            # the new code, extracted to a temp folder: its dependencies first, then the smoke test runs from it
            $tmp = Join-Path $env:TEMP "ikiz-duman-$stamp"
            New-Item -ItemType Directory $tmp | Out-Null
            $tar = Join-Path $tmp 'kod.tar'
            Invoke-Git archive -o $tar $Hedef
            & tar -xf $tar -C $tmp; Remove-Item $tar

            # packages the new code needs (e.g. pypdf for e-mail attachments): only the missing ones, pinned by uv.lock
            $plan = Dep-Plan $tmp $py
            foreach ($d in $plan.Differ) { Say "bilgi: sürüm farkı (dokunulmadı): $d" }
            if ($plan.Missing.Count) {
                Say ("eksik paketler kuruluyor: " + ($plan.Missing -join ', '))
                & uv pip install --python $py @($plan.Missing)
                if ($LASTEXITCODE -ne 0) { throw 'eksik paketler kurulamadı' }
                $left = (Dep-Plan $tmp $py).Missing
                if ($left.Count) { throw ("hâlâ eksik: " + ($left -join ', ')) }
            } else { Say 'bağımlılıklar tam (uv.lock)' }

            # smoke test: the new code from the temp copy, with the live venv, loopback only, other ports
            $cfg = Get-Content (Join-Path $Kok 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
            $tok = [guid]::NewGuid().ToString('N')
            $smoke = [ordered]@{ name = "$($cfg.name)-DUMAN"; port = $DumanPort; audio_port = $DumanPort + 1; token = $tok; peers = @();
                                 shared_dir = (Join-Path $tmp 'paylasim'); llm = @{ server_port = 8095; rpc_port = 50065 } }
            $smoke | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $tmp 'config.json') -Encoding UTF8
            $env:IKIZ_CONFIG = Join-Path $tmp 'config.json'; $env:IKIZ_LOG_DIR = Join-Path $tmp 'logs'
            $env:IKIZ_LLM_CHATS = Join-Path $tmp 'chats'; $env:IKIZ_HOST = '127.0.0.1'; $env:IKIZ_DISCOVERY_PORT = '7797'
            $proc = Start-Process -FilePath $py -ArgumentList '-m', 'ikiz' -WorkingDirectory $tmp -PassThru -WindowStyle Hidden
            foreach ($v in 'IKIZ_CONFIG', 'IKIZ_LOG_DIR', 'IKIZ_LLM_CHATS', 'IKIZ_HOST', 'IKIZ_DISCOVERY_PORT') { Remove-Item "env:$v" }
            try {
                $ok = $false
                for ($i = 0; $i -lt 40 -and -not $ok; $i++) { Start-Sleep 1; $ok = Healthy $DumanPort $tok }
                if (-not $ok) { throw "duman testi başarısız: yeni kod $DumanPort portunda sağlıklı açılmadı (kayıt: $tmp\logs)" }
                Say 'duman testi geçti: /api/status, /api/audio, /api/llm ve panel yeni kodla yanıt verdi'
            } finally {
                Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
                    Where-Object { $_.ProcessId -eq $proc.Id -or $_.ParentProcessId -eq $proc.Id } |
                    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
            }
            Say "hazırlık tamam. Geçiş: -Adim gecis -Hedef $Hedef"
        }
        'gecis' {
            if (-not $Hedef) { throw '-Hedef (commit) gerekli' }
            $Hedef = (& git.exe -C $Kok rev-parse --verify "$Hedef^{commit}").Trim()
            $d = @(Drift $Eski)
            if ($d -and -not $Zorla) { throw ("kod $Eski ile aynı değil, önce bak (ya da -Zorla):`n  " + ($d -join "`n  ")) }
            & (Join-Path $Kok '.venv\Scripts\python.exe') -c 'import numpy'
            if ($LASTEXITCODE -ne 0) { throw 'numpy yok: önce hazirlik adımını çalıştır' }
            # every package the target's uv.lock pins must be there (hazirlik installs the missing ones)
            $chk = Join-Path $env:TEMP "ikiz-dep-$((Get-Date).Ticks)"
            New-Item -ItemType Directory $chk | Out-Null
            try {
                Invoke-Git archive -o (Join-Path $chk 'k.tar') $Hedef pyproject.toml uv.lock
                & tar -xf (Join-Path $chk 'k.tar') -C $chk
                $left = (Dep-Plan $chk (Join-Path $Kok '.venv\Scripts\python.exe')).Missing
            } finally { Remove-Item $chk -Recurse -Force -ErrorAction SilentlyContinue }
            if ($left.Count) { throw ("eksik paket var, önce hazirlik adımını çalıştır: " + ($left -join ', ')) }
            Switch-Code $Hedef
            $old = AgentPid
            if (-not (Restart-Agent)) {
                Say "ajan meşgul; kod geri alınıyor ($Eski). Claude işleri/kuyruk bitince tekrar dene."
                Invoke-Git reset --hard $Eski
                exit 2
            }
            if (Wait-Healthy -OldPid $old) { Say "GEÇİŞ TAMAM: $(& git.exe -C $Kok log --oneline -1)"; break }
            Say "yeni ajan 120 sn'de sağlıklı açılmadı (bkz. logs\agent.log, logs\restart.log); $Eski commit'ine dönülüyor"
            Invoke-Git reset --hard $Eski
            $old = AgentPid
            if (Listening $Port) { $null = Restart-Agent -Force } else { Start-Agent }
            if (Wait-Healthy 90 -Basic -OldPid $old) { Say 'eski sürüm geri geldi' } else { Say 'DİKKAT: eski sürüm de açılmadı; elle bak' }
            exit 1
        }
        'geri' {
            Invoke-Git reset --hard $Eski
            $old = AgentPid
            if (Listening $Port) { $null = Restart-Agent -Force } else { Start-Agent }
            $up = Wait-Healthy 90 -Basic -OldPid $old
            Say "geri dönüldü: $(& git.exe -C $Kok log --oneline -1); ajan $(if ($up) { 'yanıt veriyor' } else { 'YANIT VERMİYOR, elle bak' })"
            if (-not $up) { exit 1 }
        }
        'kontrol' {
            Say "kod: $(& git.exe -C $Kok rev-parse --abbrev-ref HEAD) $(& git.exe -C $Kok log --oneline -1)"
            $s = Api '/api/status'; $a = Api '/api/audio'; $l = Api '/api/llm'
            Say "ajan: $($s.name) $($s.ip); ses motoru: $($a.available), hata: $($a.error); llama.cpp: $($l.engine.installed) $($l.engine.version) ($($l.engine.dir))"
            Say "sağlık: $(if (Healthy) { 'iyi' } else { 'SORUNLU' })"
        }
    }
} catch {
    Say "HATA: $($_.Exception.Message)"
    exit 1
} finally {
    Cleanup-Task
}
