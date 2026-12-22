"""啟動 TableJudger：uv run main.py

選項：
  --host 0.0.0.0     讓同網段的手機連進來（語音輸入需要 HTTPS，見 README）
  --port 8000
  --ssl              使用 certs/ 底下的自簽憑證啟動 HTTPS
  --reload           開發模式，改程式自動重啟
"""

import argparse
from pathlib import Path

import uvicorn

from app import config


def main():
    parser = argparse.ArgumentParser(description="TableJudger server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--ssl", action="store_true", help="use certs/cert.pem + certs/key.pem")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    ssl = {}
    if args.ssl:
        certs = Path(__file__).parent / "certs"
        ssl = {"ssl_certfile": str(certs / "cert.pem"), "ssl_keyfile": str(certs / "key.pem")}

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        # 只有本機的轉送程式（Tailscale）說的訪客 IP 才算數，外面的人不能自己假造
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        access_log=not config.PUBLIC,  # 公開模式不記錄訪客 IP
        **ssl,
    )


if __name__ == "__main__":
    main()
