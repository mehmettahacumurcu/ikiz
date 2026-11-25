# ikiz bekçi görevi (Görev Zamanlayıcı): ajan oturum açılınca hemen, sonra 5 dakikada bir "çalışmıyorsa başlat".
#
#   powershell -ExecutionPolicy Bypass -File .\bekci-gorevi.ps1 -Adim kur      [-Kok C:\ikiz]
#   powershell -ExecutionPolicy Bypass -File .\bekci-gorevi.ps1 -Adim kaldir
#   powershell -ExecutionPolicy Bypass -File .\bekci-gorevi.ps1 -Adim durum
#
# Görev yalnızca bu kullanıcı için ve onun oturumunda çalışır (yönetici izni gerekmez): `pythonw -m ikiz.bekci`.
# Bekçi ajan çalışıyorsa hiçbir şey yapmaz; /api/restart sürüyorsa beklemeye geçer (logs/restart.log). Kaydı:
# logs/yasam.log. Başlangıç klasöründeki ikiz.lnk kalabilir: ikinci kopya "zaten çalışıyor" deyip sessizce çıkar.
#
# Neden: Windows Başlangıç klasörünü, Run anahtarındaki programlardan (Steam, Riot...) sonra açar; oturum açıldıktan
# ~2 dk sonra. Görev Zamanlayıcı'nın "oturum açılınca" tetikleyicisi beklemez. 5 dakikalık tekrar da ajan bir
# sebeple kapanırsa onu geri getirir.
param(
    [Parameter(Mandatory)] [ValidateSet('kur', 'kaldir', 'durum')] [string]$Adim,
    [string]$Kok = '',
    [string]$Ad = 'ikiz-bekci',
    [int]$Dakika = 5
)
$ErrorActionPreference = 'Stop'
# PowerShell 5.1 leaves $PSScriptRoot empty in param defaults: the repo root (parent of scripts\) is found here
if (-not $Kok) { $Kok = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path) }
$user = "$env:USERDOMAIN\$env:USERNAME"

switch ($Adim) {
    'kur' {
        $py = Join-Path $Kok '.venv\Scripts\pythonw.exe'
        if (-not (Test-Path $py)) { throw "pythonw yok: $py" }
        $action = New-ScheduledTaskAction -Execute $py -Argument '-m ikiz.bekci' -WorkingDirectory $Kok
        $atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
        $every = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $Dakika)
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 3)
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $Ad -Action $action -Trigger $atLogon, $every -Settings $settings `
            -Principal $principal -Description 'ikiz ajanını oturum açılınca başlatır, kapanırsa geri getirir' -Force | Out-Null
        "kuruldu: $Ad ($py -m ikiz.bekci; oturum açılınca ve $Dakika dakikada bir)"
    }
    'kaldir' {
        Unregister-ScheduledTask -TaskName $Ad -Confirm:$false -ErrorAction SilentlyContinue
        "kaldırıldı: $Ad"
    }
    'durum' {
        $t = Get-ScheduledTask -TaskName $Ad -ErrorAction SilentlyContinue
        if (-not $t) { "görev yok: $Ad"; break }
        $i = Get-ScheduledTaskInfo -TaskName $Ad
        "durum: $($t.State) · son çalışma: $($i.LastRunTime) (sonuç $($i.LastTaskResult)) · sıradaki: $($i.NextRunTime)"
    }
}
