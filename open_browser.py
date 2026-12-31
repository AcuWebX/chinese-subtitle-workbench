"""Open an existing workbench, or start listening before opening the browser."""
import importlib.util
import json
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer

URL = "http://127.0.0.1:8766/"


def main():
    try:
        from subtitle_web import Handler
        if any(importlib.util.find_spec(name) is None for name in
               ("sentencepiece", "deep_translator", "faster_whisper")):
            raise ImportError()
    except ImportError:
        print("请先运行 DEPLOY.cmd 更新字幕工具组件。")
        return 1
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 8766), Handler)
    except OSError:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(URL + "api/version", timeout=2) as response:
                if json.load(response).get("app") == "subtitle-workbench":
                    webbrowser.open(URL)
                    return 0
        except (ValueError, OSError):
            pass
        print("8766 端口被占用，请关闭旧版字幕工具或其他占用该端口的服务后重试。")
        input("按 Enter 退出。")
        return 0
    print(f"字幕工作台已启动，请保持此窗口开启。\n{URL}", flush=True)
    with server:
        webbrowser.open(URL)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
