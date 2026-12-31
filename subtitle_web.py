import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from multipart import MultipartError, MultipartSegment, PushMultipartParser, parse_options_header

ROOT = Path(__file__).parent.resolve()
UPLOADS = ROOT / "web_uploads"
PYTHON = Path(sys.executable)
if PYTHON.name.lower() == "pythonw.exe":
    PYTHON = PYTHON.with_name("python.exe")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
EXTENSIONS = {".mp4", ".mkv", ".mov", ".m4v", ".avi"}
LANGUAGES = {"", "en", "ru", "zh", "ja", "ko", "fr", "de", "es", "pt", "it", "cs", "nl"}
jobs = {}
lock = threading.Lock()
queue = ThreadPoolExecutor(max_workers=1)


def desktop_path():
    if os.name == "nt":
        import ctypes
        path = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, path) == 0 and path.value:
            return Path(path.value)
    return Path.home() / "Desktop"


def update(job_id, **changes):
    with lock:
        jobs[job_id].update(changes)


def worker(job_id, source, desired, language, profile, mode):
    report = {"status": "error", "message": "处理未完成"}
    stage = "准备识别"
    update(job_id, status="processing", message=stage)
    try:
        command = [str(PYTHON), "-X", "utf8", "-m", "work.web_worker",
                   str(source), str(desired), language, profile, mode]
        result = error = None
        with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              creationflags=NO_WINDOW, text=True, encoding="utf-8", errors="replace") as process:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if "message" in event:
                    stage = event["message"]
                    update(job_id, message=stage)
                elif "error" in event:
                    error = event["error"]
                elif "result" in event:
                    result = event["result"]
        if error:
            report["message"] = error
        elif process.returncode or not result:
            report["message"] = f"{stage} 时进程中止（{process.returncode}）。请重新运行 DEPLOY.cmd 检查依赖。"
        elif all(Path(result[key]).is_file() for key in ("output", "subtitle")):
            report = dict(status="done", message="已完成", **result)
        else:
            report["message"] = "成品文件未找到，请检查输出目录。"
    except OSError as exc:
        report["message"] = f"无法启动处理程序（{type(exc).__name__}），请重新部署。"
    finally:
        try:
            source.unlink(missing_ok=True)
            source.parent.rmdir()
        except OSError:
            report["message"] += "，请稍后清理任务缓存"
        update(job_id, **report)


def receive_video(stream, headers, folder, files):
    length = int(headers.get("Content-Length", "0"))
    media, params = parse_options_header(headers.get("Content-Type", ""))
    if length <= 0 or media != "multipart/form-data" or not params.get("boundary"):
        raise ValueError("没有收到视频，请重新选择。")
    parser = PushMultipartParser(params["boundary"], content_length=length, max_segment_count=5)
    fields, filename, source = {}, None, None
    name = None
    for event in parser.parse_blocking(stream.read, chunk_size=256 * 1024):
        if isinstance(event, MultipartSegment):
            name = event.name
            if name == "video" and not filename and event.filename:
                filename = Path(event.filename).name
                ext = Path(filename).suffix.lower()
                if ext not in EXTENSIONS:
                    raise ValueError("请选择 MP4、MKV、MOV、M4V 或 AVI 视频。")
                source = folder / ("input" + ext)
                output = files.enter_context(source.open("xb"))
            elif name in {"output_dir", "language", "profile", "mode"}:
                field = bytearray()
            else:
                raise ValueError("上传内容格式错误。")
        elif event is None:
            if name == "video":
                output.close()
            else:
                fields[name] = field.decode("utf-8")
        elif name == "video":
            output.write(event)
        else:
            if len(field) + len(event) > 32768:
                raise ValueError("保存路径过长。")
            field.extend(event)
    if not source or not source.stat().st_size:
        raise ValueError("没有收到有效视频。")
    language = fields.get("language", "")
    profile, mode = fields.get("profile", "enhanced"), fields.get("mode", "auto")
    if language not in LANGUAGES or profile not in {"enhanced", "fast"} or mode not in {"auto", "local"}:
        raise ValueError("识别或翻译选项无效，请刷新网页。")
    output_dir = Path(fields.get("output_dir") or desktop_path()).resolve()
    if output_dir.is_relative_to(UPLOADS.resolve()):
        raise ValueError("请把成品保存到缓存目录以外。")
    desired = output_dir / f"{Path(filename).stem}_中文字幕{Path(filename).suffix}"
    return filename, source, desired, language, profile, mode


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        # No per-poll logging (the Windows background launcher has no console).
        pass

    def log_message(self, fmt, *args):
        if sys.stderr is not None:
            super().log_message(fmt, *args)

    def send_json(self, data, status=200):
        self.respond(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def respond(self, body, media, status=200):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        assets = {"/": ("subtitle_web.html", "text/html; charset=utf-8"),
                  "/logo.webp": ("logo.webp", "image/webp"), "/favicon.ico": ("favicon.ico", "image/x-icon")}
        if path in assets:
            filename, media = assets[path]
            self.respond((ROOT / filename).read_bytes(), media)
        elif path == "/api/version":
            self.send_json({"app": "subtitle-workbench", "version": 2})
        elif path == "/api/jobs":
            with lock:
                snapshot = {key: dict(job) for key, job in jobs.items()}
            self.send_json(snapshot)
        elif path.startswith("/api/jobs/"):
            with lock:
                snapshot = dict(jobs.get(path.rsplit("/", 1)[-1], {"status": "missing"}))
            self.send_json(snapshot)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{self.server.server_port}",
                                              f"http://localhost:{self.server.server_port}"):
            self.send_error(403)
            return
        if self.path == "/api/select-folder":
            result = subprocess.run([str(PYTHON), "-X", "utf8", str(ROOT / "choose_folder.py"), "--output"],
                                    creationflags=NO_WINDOW, capture_output=True, text=True, encoding="utf-8", errors="replace")
            selected = result.stdout.strip()
            if result.returncode:
                self.send_json({"error": "无法打开文件夹选择框，请检查 Python 是否安装 Tk。"}, 500)
            else:
                self.send_json({"path": selected if selected and Path(selected).is_dir() else ""})
        elif self.path == "/api/cleanup":
            self.cleanup()
        elif self.path == "/api/upload":
            self.upload()
        elif self.path.startswith("/api/reveal/"):
            with lock:
                job = jobs.get(self.path.rsplit("/", 1)[-1], {})
                path = job.get("output") if job.get("status") == "done" else None
            if not path or not Path(path).is_file():
                self.send_json({"error": "成品已被移动或删除。"}, 404)
            else:
                os.startfile(str(Path(path).parent))
                self.send_json({"ok": True})
        else:
            self.send_error(404)

    def upload(self):
        job_id = uuid.uuid4().hex
        folder = UPLOADS / job_id
        update_state = {"status": "uploading", "message": "正在接收视频"}
        with lock:
            jobs[job_id] = update_state
        try:
            folder.mkdir(parents=True)
            with ExitStack() as files:
                filename, *args = receive_video(self.rfile, self.headers, folder, files)
            update(job_id, status="queued", message="等待处理", filename=filename)
            queue.submit(worker, job_id, *args)
        except (ValueError, OSError, MultipartError) as exc:
            shutil.rmtree(folder, ignore_errors=True)
            with lock:
                jobs.pop(job_id, None)
            message = str(exc) if type(exc) is ValueError else "接收失败，请检查磁盘空间和视频文件。"
            self.send_json({"error": message}, 400)
            return
        self.send_json({"id": job_id})

    def cleanup(self):
        with lock:
            if any(j["status"] not in {"error", "done"} for j in jobs.values()):
                result, status = {"error": "还有任务在运行，请等全部完成再清理。"}, 409
            else:
                try:
                    removed = len(jobs)
                    if UPLOADS.is_dir():
                        for item in UPLOADS.iterdir():
                            if item.is_symlink() or item.is_file():
                                item.unlink()
                            elif item.is_dir():
                                shutil.rmtree(item)
                    jobs.clear()
                    result, status = {"removed": removed}, 200
                except OSError:
                    result, status = {"error": "缓存被占用，请稍后再试。"}, 500
        self.send_json(result, status)


if __name__ == "__main__":
    print("字幕工具运行于 http://127.0.0.1:8766")
    ThreadingHTTPServer(("127.0.0.1", 8766), Handler).serve_forever()
