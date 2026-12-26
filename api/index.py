import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import app


class VercelRewritePathMiddleware:
    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        query_items = parse_qsl(
            environ.get("QUERY_STRING", ""),
            keep_blank_values=True,
        )
        original_path = None
        remaining_query_items = []
        for key, value in query_items:
            if key == "__vercel_original_path":
                original_path = value
            else:
                remaining_query_items.append((key, value))

        if original_path is not None:
            if not original_path.startswith("/") or "\x00" in original_path:
                start_response(
                    "400 Bad Request",
                    [("Content-Type", "text/plain; charset=utf-8")],
                )
                return [b"Invalid rewritten request path."]
            environ["PATH_INFO"] = original_path
            environ["QUERY_STRING"] = urlencode(remaining_query_items)

        path_info = environ.get("PATH_INFO", "")
        function_prefix = "/api/index"
        if path_info.rstrip("/") == function_prefix:
            environ["PATH_INFO"] = "/"
        elif path_info.startswith(function_prefix + "/"):
            environ["PATH_INFO"] = path_info[len(function_prefix) :]

        return self.wsgi_app(environ, start_response)


app.wsgi_app = VercelRewritePathMiddleware(app.wsgi_app)

__all__ = ["app"]
