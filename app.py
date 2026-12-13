import argparse
import base64
import errno
import io
import json
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import parse_qs, urlsplit

from PIL import Image, UnidentifiedImageError

from renderer import GLOWS, MAX_SCALE, METALS, MIN_SCALE, STYLES, read_image, render_gif


ROOT = Path(__file__).resolve().parent
LIMIT = 20 * 1024 * 1024
PROGRESS_TYPE = "application/x-ndjson"
RENDER_SLOT = BoundedSemaphore(1)
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/demo.png": ("demo.png", "image/png"),
    "/demo.gif": ("demo.gif", "image/gif"),
}


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, body, kind="text/plain; charset=utf-8", *, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if kind.startswith("text/html"):
            self.send_header("Cache-Control", "no-cache")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        asset = FILES.get(urlsplit(self.path).path)
        if asset:
            filename, kind = asset
            file = ROOT / filename
            if file.is_file():
                self.respond(HTTPStatus.OK, file.read_bytes(), kind)
                return
        self.respond(HTTPStatus.NOT_FOUND, "找不到此资源".encode())

    def send_event(self, event):
        self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
        self.wfile.flush()

    def read_upload(self, size):
        try:
            return read_image(self.rfile.read(size))
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
            self.respond(HTTPStatus.BAD_REQUEST, "无法读取图片，请检查文件是否有效且低于 3200 万像素。".encode())
            return None

    def crop_preview(self, size):
        image = self.read_upload(size)
        if image is None:
            return
        width, height = image.size
        image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        with io.BytesIO() as result:
            image.save(result, "PNG")
            self.respond(HTTPStatus.OK, result.getvalue(), "image/png", headers=(
                ("X-Image-Width", str(width)), ("X-Image-Height", str(height)),
                ("Cache-Control", "no-store"),
            ))

    def do_POST(self):
        url = urlsplit(self.path)
        if url.path not in {"/render", "/crop-preview"}:
            self.respond(HTTPStatus.NOT_FOUND, "找不到此资源".encode())
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= LIMIT:
            self.respond(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请选择不超过 20 MB 的图片。".encode())
            return
        if url.path == "/crop-preview":
            self.crop_preview(size)
            return
        opts = parse_qs(url.query)
        style, metal, glow = (opts.get(key, ["auto"])[0] for key in ("style", "metal", "glow"))
        if style not in STYLES or metal not in METALS or glow not in GLOWS:
            self.respond(HTTPStatus.BAD_REQUEST, "无效的渲染选项。".encode())
            return
        try:
            scale = int(opts.get("scale", ["100"])[0])
        except ValueError:
            scale = 0
        if not MIN_SCALE <= scale <= MAX_SCALE:
            self.respond(HTTPStatus.BAD_REQUEST, f"卡面大小必须在 {MIN_SCALE}% 到 {MAX_SCALE}% 之间。".encode())
            return
        crop = None
        if "crop" in opts:
            try:
                x, y, width, height = map(int, opts["crop"][0].split(","))
                if min(x, y) < 0 or min(width, height) < 1:
                    raise ValueError
                crop = (x, y, x + width, y + height)
            except ValueError:
                self.respond(HTTPStatus.BAD_REQUEST, "无效的裁切区域。".encode())
                return
        if not RENDER_SLOT.acquire(blocking=False):
            self.respond(HTTPStatus.SERVICE_UNAVAILABLE, "渲染器正在处理另一张卡片，请稍后再试。".encode())
            return
        try:
            image = self.read_upload(size)
            if image is None:
                return
            if crop is not None:
                if crop[2] > image.width or crop[3] > image.height:
                    self.respond(HTTPStatus.BAD_REQUEST, "裁切区域超出原图边界。".encode())
                    return
                image = image.crop(crop)
            self.render_image(image, style, metal, glow, scale)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.log_message("浏览器断开了连接")
        finally:
            RENDER_SLOT.release()

    def render_image(self, image, style, metal, glow, scale):
        stream = self.headers.get("Accept") == PROGRESS_TYPE
        progress = None
        if stream:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", PROGRESS_TYPE)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            def progress(percent, message):
                self.send_event({"type": "progress", "percent": percent, "message": message})

        with io.BytesIO() as result:
            try:
                render_gif(image, result, style, metal, glow, scale=scale, progress=progress)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                raise
            except Exception:
                traceback.print_exc()
                message = "渲染失败，详情已记录在启动窗口。"
                if stream:
                    self.send_event({"type": "error", "message": message})
                else:
                    self.respond(HTTPStatus.INTERNAL_SERVER_ERROR, message.encode())
                return
            if not stream:
                self.respond(HTTPStatus.OK, result.getvalue(), "image/gif")
                return

            progress(99, "正在传输 GIF")
            result.seek(0)
            while chunk := result.read(48 * 1024):
                self.send_event({"type": "gif", "data": base64.b64encode(chunk).decode("ascii")})
            self.send_event({"type": "done"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="启动后在默认浏览器打开网页")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as error:
        if args.port != 8765 or error.errno not in {errno.EACCES, errno.EADDRINUSE}:
            raise
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    with server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"全息闪卡工坊 · {url}", flush=True)
        print("请保留此窗口。关闭窗口或按 Ctrl+C 会停止渲染服务。", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
