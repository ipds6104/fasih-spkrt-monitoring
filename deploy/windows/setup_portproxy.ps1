# Opsional (Hanya untuk Mode 2 PC: Windows VPN Relay -> Linux Server)
# Jalankan di PowerShell (Run as Administrator) pada PC Windows yang terkoneksi VPN BPS & Tailscale
param(
    [Parameter(Mandatory=$true)]
    [string]$TailscaleIP,
    [int]$ListenPort = 8889,
    [string]$FasihOriginIP = "10.1.110.13"
)

netsh interface portproxy delete v4tov4 listenport=$ListenPort listenaddress=$TailscaleIP 2>$null | Out-Null
netsh interface portproxy add v4tov4 listenport=$ListenPort listenaddress=$TailscaleIP connectport=443 connectaddress=$FasihOriginIP

if (-not (Get-NetFirewallRule -DisplayName "FASIH_VPN_Relay_$ListenPort" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName "FASIH_VPN_Relay_$ListenPort" -Direction Inbound -Protocol TCP -LocalPort $ListenPort -RemoteAddress 100.64.0.0/10 -Action Allow | Out-Null
}

netsh interface portproxy show all
