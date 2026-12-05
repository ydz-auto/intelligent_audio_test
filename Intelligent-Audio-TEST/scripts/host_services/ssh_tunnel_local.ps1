# SSH tunnel for the LOCAL-DOCKER deployment (current machine).
# Cloud-scheme script: ssh_tunnel.ps1 (do not change it).
#   forward: local 127.0.0.1:18888 -> cloud eval_server (127.0.0.1:8888)
#            local 127.0.0.1:18889 -> cloud COS downlink proxy (127.0.0.1:18889)
#   reverse: cloud 172.18.0.1:5700/6379 -> local api_gateway / redis
# Launched at logon from Startup folder; reconnects after 5s on failure.
# NOTE: keep this file ASCII-only (Windows PowerShell 5.1 reads non-BOM files as ANSI).
$sshExe = 'C:\Windows\System32\OpenSSH\ssh.exe'
$log = Join-Path $PSScriptRoot '..\..\logs\host_services\ssh_tunnel_local.log'
$sshArgs = @(
  '-N',
  '-o', 'ExitOnForwardFailure=yes',
  '-o', 'ServerAliveInterval=30',
  '-o', 'ServerAliveCountMax=3',
  '-o', 'BatchMode=yes',
  '-L', '127.0.0.1:18888:127.0.0.1:8888',
  '-L', '127.0.0.1:18889:127.0.0.1:18889',
  '-R', '172.18.0.1:5700:127.0.0.1:5700',
  '-R', '172.18.0.1:6379:127.0.0.1:6379',
  '-R', '127.0.0.1:15000:127.0.0.1:5700',
  'ubuntu@106.54.49.79'
)
while ($true) {
  "$(Get-Date -Format s) tunnel start: $sshExe $($sshArgs -join ' ')" |
    Out-File -Append -Encoding utf8 $log
  try {
    & $sshExe @sshArgs 2>&1 | Out-File -Append -Encoding utf8 $log
  } catch {
    "$(Get-Date -Format s) tunnel error: $_" | Out-File -Append -Encoding utf8 $log
  }
  "$(Get-Date -Format s) tunnel exit, retry in 5s" | Out-File -Append -Encoding utf8 $log
  Start-Sleep -Seconds 5
}
