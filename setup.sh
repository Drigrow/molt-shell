#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
python3 -c 'import sys,sqlite3,ssl; assert sys.version_info >= (3,9)' || { echo '需要 Python 3.9+、sqlite3 和 ssl'; exit 1; }
if [ ! -e .env ]; then
  python3 - <<'PY'
from pathlib import Path
import secrets
with open('.env','x') as f:
    for line in Path('.env.example').read_text().splitlines():
        if line in ('MOLT_PASSWORD=', 'MOLT_RESCUE='):
            line+=secrets.token_urlsafe(24)
        print(line,file=f)
PY
  echo '已生成 .env，两个密码请在本机查看。'
fi
chmod 600 .env
if [ -t 0 ] && [ "${1:-}" != "--non-interactive" ]; then
  set -a
  . ./.env
  set +a
  python3 -B providers.py
fi
echo '启动 ./run.sh | 默认 http://127.0.0.1:8787/ | 救援 /shell'
