#!/usr/bin/env bash
# 云端安装「音频只读流代理」：systemd 服务 + Caddy /media 路由（幂等）。
# 由 migration/deploy_cos_stream_proxy.ps1 上传后以 sudo 执行。
set -euo pipefail

SRC=/tmp/cos_stream_proxy.py
ENV_SRC=/tmp/cloud.env
APP_DIR=/opt/iat-cos-stream-proxy
ENV_DST=/etc/iat-cos-stream-proxy.env
UNIT=/etc/systemd/system/iat-cos-stream-proxy.service
CADDY=/etc/gptlive/media-caddy/Caddyfile
PORT=18990

install -d -m 755 "$APP_DIR"
install -m 644 "$SRC" "$APP_DIR/cos_stream_proxy.py"

umask 077
{
  grep -E '^(OSS_ACCESS_KEY|OSS_SECRET_KEY|OSS_BUCKET_NAME|OSS_ENDPOINT|OSS_REGION|OSS_KEY_PREFIX)=' "$ENV_SRC"
  echo "PORT=$PORT"
  echo 'ALLOWED_PREFIXES=audios'
} > "$ENV_DST"
chmod 600 "$ENV_DST"

cat > "$UNIT" <<'EOF'
[Unit]
Description=COS read-only audio stream proxy (local-migrated stack)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=/etc/iat-cos-stream-proxy.env
ExecStart=/usr/bin/python3 /opt/iat-cos-stream-proxy/cos_stream_proxy.py
Restart=always
RestartSec=2
User=ubuntu
Group=ubuntu
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable iat-cos-stream-proxy >/dev/null 2>&1 || true
systemctl restart iat-cos-stream-proxy
sleep 1
systemctl is-active iat-cos-stream-proxy

if ! grep -q '@iat_audio_stream' "$CADDY"; then
  cp -a "$CADDY" "$CADDY.bak-$(date +%Y%m%d-%H%M%S)"
  python3 - "$CADDY" <<'PY'
import sys

path = sys.argv[1]
with open(path, encoding='utf-8') as f:
    content = f.read()

block = """    # 音频只读流代理：浏览器 <- 云 <- COS 内网（支持 Range/206）
    @iat_audio_stream path /media
    handle @iat_audio_stream {
        reverse_proxy 127.0.0.1:18990 {
            flush_interval -1
            transport http {
                response_header_timeout 300s
            }
        }
    }

"""

markers = [
    '    # Local evaluator API for the portable offline-inference client.',
    '    @iat_ingress {',
]
for marker in markers:
    idx = content.find(marker)
    if idx >= 0:
        content = content[:idx] + block + content[idx:]
        break
else:
    raise SystemExit('Caddyfile insertion marker not found')

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
PY
  /usr/local/bin/caddy validate --config "$CADDY" --adapter caddyfile
  systemctl restart gptlive-media-caddy
  sleep 1
  systemctl is-active gptlive-media-caddy
else
  echo 'caddy route already present'
fi

rm -f "$ENV_SRC"
echo 'install ok'
