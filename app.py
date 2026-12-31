#!/usr/bin/env python3
"""Local web app for uploading IGC flight logs and downloading terrain STLs."""

import gzip
import json
import os
import re
import shutil
import urllib.error
import urllib.parse
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import igc2stl

ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"
OUTPUT_ROOT = ROOT / "generated"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
PORT = 8000
MODEL_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def normalize_plaque_options(raw_options):
    if not isinstance(raw_options, dict):
        raise RequestError(400, "As opções da plaquinha são inválidas.")

    fields = raw_options.get("fields", [])
    allowed_fields = {"pilot", "date", "duration", "distance"}
    if not isinstance(fields, list) or any(
        not isinstance(field, str) or field not in allowed_fields for field in fields
    ):
        raise RequestError(400, "Os campos selecionados para a plaquinha são inválidos.")

    custom_text = raw_options.get("custom_text", "")
    if not isinstance(custom_text, str) or len(custom_text) > 40:
        raise RequestError(400, "O texto de Outro deve ter até 40 caracteres.")

    raw_values = raw_options.get("values", {})
    value_limits = {"pilot": 60, "date": 20, "duration": 20, "distance": 24}
    if not isinstance(raw_values, dict) or any(
        key not in value_limits
        or not isinstance(value, str)
        or len(value) > value_limits[key]
        for key, value in raw_values.items()
    ):
        raise RequestError(400, "Os valores da plaquinha são inválidos.")

    return {
        "enabled": raw_options.get("enabled") is True,
        "fields": fields,
        "values": {
            key: value.replace("\r", " ").replace("\n", " ").strip()
            for key, value in raw_values.items()
        },
        "include_custom": raw_options.get("include_custom") is True,
        "custom_text": custom_text.replace("\r", " ").replace("\n", " ").strip(),
    }


def handle_upload(filename, content, raw_plaque_options=None):
    if Path(filename).suffix.casefold() != ".igc":
        raise RequestError(400, "Escolha um arquivo com extensão .igc.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise RequestError(413, "O arquivo excede o limite de 15 MB.")
    if not content:
        raise RequestError(400, "O arquivo está vazio.")

    try:
        points, metadata = igc2stl.parse_igc(
            content.decode("ascii", errors="ignore")
        )
    except ValueError as error:
        raise RequestError(400, str(error)) from error

    options = normalize_plaque_options(
        {} if raw_plaque_options is None else raw_plaque_options
    )
    label_lines = igc2stl.plaque_lines(metadata, options)
    model_id = uuid.uuid4().hex
    job_folder = OUTPUT_ROOT / model_id
    generation_options = {"grid": 160} if os.environ.get("RENDER") == "true" else {}
    try:
        result = igc2stl.generate_stl(
            points,
            job_folder,
            elevation_cache=ROOT / "elevation",
            plate_lines=label_lines,
            **generation_options,
        )
        terrain_path = result.pop("terrain_path")
        track_path = result.pop("track_path")
        archive_path = job_folder / "flight-model.zip"
        with zipfile.ZipFile(
            archive_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as archive:
            archive.write(terrain_path, "terrain.stl")
            archive.write(track_path, "track.stl")
    except (
        OSError,
        RuntimeError,
        ValueError,
        urllib.error.URLError,
        gzip.BadGzipFile,
    ):
        shutil.rmtree(job_folder, ignore_errors=True)
        raise

    result.update(
        {
            "model_id": model_id,
            "download_url": f"/api/models/{model_id}/download.zip",
            "terrain_preview_url": f"/api/models/{model_id}/terrain.stl",
            "track_preview_url": f"/api/models/{model_id}/track.stl",
            "filename": "flight-model.zip",
            "plaque_lines": label_lines,
        }
    )
    return result


class AppHandler(BaseHTTPRequestHandler):
    server_version = "IGC2STL/1.0"

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        static_file = STATIC_FILES.get(parsed.path)
        if static_file:
            path = WEB_ROOT / static_file[0]
            self._send_bytes(200, path.read_bytes(), static_file[1])
            return

        match = re.fullmatch(
            r"/api/models/([0-9a-f]{32})/(terrain\.stl|track\.stl|download\.zip)",
            parsed.path,
        )
        if match:
            self._send_model(match.group(1), match.group(2))
            return

        self._send_json(404, {"error": "Página não encontrada."})

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/api/generate":
            self._send_json(404, {"error": "Página não encontrada."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Tamanho do upload inválido."})
            return
        if content_length <= 0:
            self._send_json(400, {"error": "Selecione um arquivo IGC."})
            return
        if content_length > MAX_UPLOAD_BYTES:
            self._send_json(413, {"error": "O arquivo excede o limite de 15 MB."})
            return

        filename = urllib.parse.unquote(self.headers.get("X-Filename", ""))
        raw_options = self.headers.get("X-Plaque-Options", "{}")
        try:
            plaque_options = json.loads(urllib.parse.unquote(raw_options))
        except json.JSONDecodeError:
            self._send_json(400, {"error": "As opções da plaquinha são inválidas."})
            return
        content = self.rfile.read(content_length)
        if len(content) != content_length:
            self._send_json(400, {"error": "O upload foi interrompido. Tente novamente."})
            return

        try:
            result = handle_upload(filename, content, plaque_options)
        except RequestError as error:
            self._send_json(error.status, {"error": str(error)})
            return
        except (OSError, RuntimeError, ValueError, urllib.error.URLError, gzip.BadGzipFile) as error:
            self.log_error("STL generation failed: %s", error)
            self._send_json(
                502,
                {"error": "Não foi possível gerar o modelo. Confira a conexão e tente novamente."},
            )
            return

        self._send_json(200, result)

    def _send_model(self, model_id, filename):
        if not MODEL_ID_PATTERN.fullmatch(model_id):
            self._send_json(404, {"error": "Modelo não encontrado."})
            return
        if filename == "download.zip":
            model_path = OUTPUT_ROOT / model_id / "flight-model.zip"
            content_type = "application/zip"
            attachment_name = "flight-model.zip"
        elif filename in ("terrain.stl", "track.stl"):
            model_path = OUTPUT_ROOT / model_id / filename
            content_type = "model/stl"
            attachment_name = None
        else:
            self._send_json(404, {"error": "Modelo não encontrado."})
            return
        if not model_path.is_file():
            self._send_json(404, {"error": "Modelo expirado ou não encontrado. Gere novamente."})
            return
        headers = {}
        if attachment_name:
            headers["Content-Disposition"] = (
                f'attachment; filename="{attachment_name}"'
            )
        self._send_bytes(
            200,
            model_path.read_bytes(),
            content_type,
            headers=headers,
        )

    def _send_json(self, status, value):
        self._send_bytes(
            status,
            json.dumps(value, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _send_bytes(self, status, content, content_type, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format_string, *args):
        print(f"{self.address_string()} - {format_string % args}")


def main():
    OUTPUT_ROOT.mkdir(exist_ok=True)
    on_render = os.environ.get("RENDER") == "true"
    host = "0.0.0.0" if on_render else "127.0.0.1"
    port = int(os.environ.get("PORT", "10000")) if on_render else PORT
    server = ThreadingHTTPServer((host, port), AppHandler)
    print(f"IGC2STL ouvindo em {host}:{port} (Ctrl+C para encerrar)")
    if not on_render:
        webbrowser.open(f"http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor encerrado.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
