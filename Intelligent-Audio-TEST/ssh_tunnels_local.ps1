# SSH tunnels for the LOCAL-DOCKER deployment (current machine).
# The cloud-scheme script is ssh_tunnels.ps1 (do not change it).
#
#   Forward -L (local 127.0.0.1 -> server):
#     18888 -> 127.0.0.1:8888   eval_server (local evaluation_service uses host.docker.internal:18888)
#     18889 -> 127.0.0.1:18889  COS downlink proxy (containers use host.docker.internal:18889)
#
#   Reverse -R (server 172.18.0.1 -> local):
#     172.18.0.1:5700 -> 127.0.0.1:5700   local api_gateway (cloud frontend nginx upstream)
#     172.18.0.1:6379 -> 127.0.0.1:6379   local redis (cloud eval_server result channel)
#
# NOTE: keep this file ASCII-only (Windows PowerShell 5.1 reads .ps1 as ANSI).
#
# Usage:
#   pwsh -File ssh_tunnels_local.ps1 start
#   pwsh -File ssh_tunnels_local.ps1 stop
#   pwsh -File ssh_tunnels_local.ps1 status
param([Parameter(Mandatory=$true)][ValidateSet('start','stop','status')][string]$Action)

$SshHost = '106.54.49.79'
$SshUser = 'ubuntu'
$ReverseBind = '172.18.0.1'   # server docker bridge gateway (GatewayPorts clientspecified enabled)

$Forwards = @(
    '-L', '18888:127.0.0.1:8888',
    '-L', '18889:127.0.0.1:18889'
)
# media2.xiaoe.site: caddy routes /api to 127.0.0.1:15000 (legacy gateway port).
# Keep caddy untouched and forward that port to the local gateway as well.
$Reverses = @(
    '-R', "${ReverseBind}:5700:127.0.0.1:5700",
    '-R', "${ReverseBind}:6379:127.0.0.1:6379",
    '-R', '127.0.0.1:15000:127.0.0.1:5700'
)

$ProbePorts = @(18888)

# Runs on the server before a fresh tunnel: kill sshd sessions that still own the
# reverse binds but have no child process (dead client / half-open session).
# Sessions with a child (interactive shells) are skipped.
# Sent as base64 so PowerShell never strips inner quotes or injects a BOM.
$RemoteCleanup = @'
for bind in 172.18.0.1:5700 172.18.0.1:6379 127.0.0.1:15000; do
  for pid in $(sudo -n ss -ltnp 2>/dev/null | grep -F "$bind" | grep -o "pid=[0-9]*" | cut -d= -f2 | sort -u); do
    if [ -n "$(pgrep -P "$pid" 2>/dev/null)" ]; then
      echo "skip pid=$pid ($bind, has child)"
    else
      sudo -n kill "$pid" 2>/dev/null && echo "killed stale pid=$pid ($bind)"
    fi
  done
done
'@

function Test-TunnelUp {
    foreach ($p in $ProbePorts) {
        $t = Test-NetConnection -ComputerName 127.0.0.1 -Port $p -WarningAction SilentlyContinue -InformationLevel Quiet
        if ($t) { return $true }
    }
    return $false
}

function Start-Tunnel {
    if (Test-TunnelUp) {
        Write-Host '[tunnel] already running'
        return
    }
    # A dropped network link can leave a half-open session on the server that still
    # owns 172.18.0.1:5700/6379. The next -R bind then fails and ExitOnForwardFailure
    # kills ssh before -L opens, so the watchdog retries forever with no tunnel.
    # With no local ssh process at all, every owner of those ports is stale.
    $sshAlive = Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match '106\.54\.49\.79' -and $_.CommandLine -match '\s-N\s' }
    if ($sshAlive) {
        Write-Host '[tunnel] ssh process alive but probe port closed (server-side deps?), skip stale cleanup'
    } else {
        Write-Host '[tunnel] clearing stale server-side reverse binds 172.18.0.1:5700/6379 + 127.0.0.1:15000'
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($RemoteCleanup))
        ssh -o BatchMode=yes -o ConnectTimeout=10 "${SshUser}@${SshHost}" "echo $b64 | base64 -d | bash" 2>&1 |
            ForEach-Object { Write-Host "  [clean] $_" }
    }
    $sshArgs = @('-N', '-T',
        '-o', 'ServerAliveInterval=30',
        '-o', 'ServerAliveCountMax=3',
        '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ConnectTimeout=15') + $Forwards + $Reverses + @("${SshUser}@${SshHost}")
    $argStr = $sshArgs -join ' '
    $log = Join-Path $PSScriptRoot 'logs\ssh_tunnels_local.log'
    $errLog = Join-Path $PSScriptRoot 'logs\ssh_tunnels_local.err.log'
    New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
    $p = Start-Process ssh -ArgumentList $argStr -WindowStyle Hidden `
        -RedirectStandardOutput $log -RedirectStandardError $errLog -PassThru
    Start-Sleep -Seconds 6
    if (Test-TunnelUp) {
        Write-Host "[tunnel] started pid=$($p.Id)"
    } else {
        Write-Host '[tunnel] local ports not open yet, log: ' $errLog
        Get-Content $errLog -Tail 10 -ErrorAction SilentlyContinue
    }
}

function Stop-Tunnel {
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match '106\.54\.49\.79' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Write-Host '[tunnel] stopped'
}

function Show-Status {
    foreach ($p in $ProbePorts) {
        $t = Test-NetConnection -ComputerName 127.0.0.1 -Port $p -WarningAction SilentlyContinue -InformationLevel Quiet
        $state = if ($t) { 'OPEN' } else { 'closed' }
        Write-Host ("  127.0.0.1:{0}  {1}" -f $p, $state)
    }
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match '106\.54\.49\.79' } |
        Select-Object ProcessId, @{n='cmd'; e={$_.CommandLine.Substring(0, [Math]::Min(80, $_.CommandLine.Length))}} | Format-Table -AutoSize
}

switch ($Action) {
    'start'  { Start-Tunnel }
    'stop'   { Stop-Tunnel }
    'status' { Show-Status }
}
