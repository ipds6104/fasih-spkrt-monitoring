# Jalankan di PowerShell (Run as Administrator) pada PC Windows (bps6104-7)
# Untuk memperkecil peluang Tailscale dan GlobalProtect VPN putus karena Sleep / Power Saving.
$ErrorActionPreference = "Continue"

Write-Host "[1/4] Menonaktifkan Sleep & Hibernate saat tercolok listrik (AC)..."
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0

Write-Host "[2/4] Menonaktifkan hemat daya pada adapter jaringan aktif..."
Get-NetAdapter | Where-Object { $_.Status -eq "Up" } | ForEach-Object {
    try {
        Disable-NetAdapterPowerManagement -Name $_.Name -ErrorAction Stop
        Write-Host "  - Power management disabled: $($_.Name)"
    } catch {
        Write-Host "  - Skip $($_.Name): $($_.Exception.Message)"
    }
}

Write-Host "[3/4] Memastikan service Tailscale & IP Helper (portproxy) Automatic & Running..."
foreach ($svc in @("Tailscale", "iphlpsvc")) {
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s) {
        Set-Service -Name $svc -StartupType Automatic
        if ($s.Status -ne "Running") { Start-Service -Name $svc }
        Write-Host "  - Service $svc : Automatic / $($s.Status)"
    }
}

Write-Host "[4/4] Mengaktifkan Tailscale unattended mode (jika tersedia)..."
$ts = Get-Command tailscale -ErrorAction SilentlyContinue
if ($ts) {
    & tailscale up --unattended 2>&1 | Out-String | Write-Host
} else {
    Write-Host "  - CLI tailscale tidak ditemukan di PATH (aktifkan 'Run unattended' lewat ikon tray Tailscale)."
}

Write-Host "`nSelesai! Status portproxy saat ini:"
netsh interface portproxy show all
