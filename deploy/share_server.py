"""Static download server for finished videos (motion_video.share), meant to bind to the
tailnet address only. No directory listings and no access log, so the unguessable
share paths never show up anywhere.

usage: share_server.py <bind address> <port> <share dir>
"""

import functools
import http.server
import os
import re
import shutil
import sys


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    # facts.txt is Chinese; without a charset phone browsers show it garbled
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".txt": "text/plain; charset=utf-8"}
    _range = None

    def log_message(self, format, *args):  # noqa: A002 - signature from the base class
        pass

    def list_directory(self, path):
        self.send_error(404)
        return None

    # Phone video players ask for byte ranges; answering them lets a video start
    # and seek before the whole file has arrived.
    def send_head(self):
        self._range = None
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        path = self.translate_path(self.path)
        if not m or not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        a, b = m.groups()
        if a == "":
            start, end = max(0, size - int(b or 0)), size - 1
        else:
            start, end = int(a), min(size - 1, int(b) if b else size - 1)
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return None
        f = open(path, "rb")
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Last-Modified", self.date_time_string(int(os.path.getmtime(path))))
        self.end_headers()
        self._range = end - start + 1
        return f

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def copyfile(self, source, outputfile):
        try:
            if self._range is None:
                shutil.copyfileobj(source, outputfile, 1 << 20)
                return
            left = self._range
            while left > 0:
                chunk = source.read(min(left, 1 << 20))
                if not chunk:
                    break
                outputfile.write(chunk)
                left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the player stopped this request (normal when seeking)


def main() -> None:
    bind, port, root = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    handler = functools.partial(QuietHandler, directory=root)
    http.server.ThreadingHTTPServer((bind, port), handler).serve_forever()


if __name__ == "__main__":
    main()
