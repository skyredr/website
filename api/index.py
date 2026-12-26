import sys
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import app


class VercelRewritePathMiddleware:
    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        environ.setdefault(
            "vercel.original_path_info",
            environ.get("PATH_INFO", ""),
        )
        environ.setdefault(
            "vercel.original_query_string",
            environ.get("QUERY_STRING", ""),
        )
        query_string = environ.get("QUERY_STRING", "")
        query_items = parse_qsl(query_string, keep_blank_values=True)
        function_prefix = "/api/index"
        path_info = environ.get("PATH_INFO", "")
        script_name = environ.get("SCRIPT_NAME", "")
        combined_path = (
            script_name.rstrip("/") + "/" + path_info.lstrip("/")
            if script_name
            else path_info
        )
        is_function_request = (
            path_info.rstrip("/") == function_prefix
            or path_info.startswith(function_prefix + "/")
            or combined_path.rstrip("/") == function_prefix
            or combined_path.startswith(function_prefix + "/")
        )
        original_paths = []
        for part in query_string.split("&"):
            key, _, value = part.partition("=")
            if unquote(key) == "__vercel_original_path":
                original_paths.append(unquote(value))
        original_path = (
            original_paths[-1]
            if is_function_request and original_paths
            else None
        )
        remaining_query_items = [
            (key, value)
            for key, value in query_items
            if not (is_function_request and key == "__vercel_original_path")
        ]

        if original_path is None and is_function_request:
            fallback_path = next(
                (value for key, value in query_items if key == "path"),
                None,
            )
            if fallback_path is not None:
                original_path = (
                    fallback_path
                    if fallback_path.startswith("/")
                    else "/" + fallback_path
                )
                remaining_query_items = [
                    (key, value)
                    for key, value in remaining_query_items
                    if key != "path"
                ]
            else:
                matched_path = environ.get("HTTP_X_MATCHED_PATH", "").split("?", 1)[0]
                if (
                    matched_path.startswith("/")
                    and matched_path.rstrip("/") != function_prefix
                ):
                    original_path = matched_path

        if original_path is not None:
            if not original_path.startswith("/") or "\x00" in original_path:
                start_response(
                    "400 Bad Request",
                    [("Content-Type", "text/plain; charset=utf-8")],
                )
                return [b"Invalid rewritten request path."]
            environ["PATH_INFO"] = original_path
            environ["SCRIPT_NAME"] = ""
            environ["QUERY_STRING"] = urlencode(remaining_query_items)
        elif script_name:
            environ["PATH_INFO"] = combined_path
            environ["SCRIPT_NAME"] = ""

        path_info = environ.get("PATH_INFO", "")
        if path_info.rstrip("/") == function_prefix:
            environ["PATH_INFO"] = "/"
        elif path_info.startswith(function_prefix + "/"):
            environ["PATH_INFO"] = path_info[len(function_prefix) :]

        if (
            environ.get("PATH_INFO", "").rstrip("/") == "/favicon.ico"
            and not (PROJECT_ROOT / "static" / "favicon.svg").is_file()
        ):
            start_response("204 No Content", [("Content-Length", "0")])
            return []

        return self.wsgi_app(environ, start_response)


app.wsgi_app = VercelRewritePathMiddleware(app.wsgi_app)

__all__ = ["app"]
