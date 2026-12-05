# Watchdog for the LOCAL-DOCKER deployment: keep ssh_tunnels_local.ps1 alive.
# The cloud-scheme watchdog is ssh_tunnels_watchdog.ps1 (do not change it).
# Loops forever (hidden), probes local 18888 (eval_server forward), restarts tunnel if down.
$probePort = 18888
$tunnelScript = Join-Path $PSScriptRoot 'ssh_tunnels_local.ps1'

function Test-TunnelAlive {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $ok = $client.ConnectAsync('127.0.0.1', $probePort).Wait(3000)
        $client.Close()
        return [bool]$ok
    } catch {
        return $false
    }
}

while ($true) {
    if (-not (Test-TunnelAlive)) {
        powershell -NoProfile -ExecutionPolicy Bypass -File $tunnelScript start | Out-Null
    }
    Start-Sleep -Seconds 20
}
