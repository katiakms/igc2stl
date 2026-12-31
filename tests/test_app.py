import http.client
import json
import os
import tempfile
import threading
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app
import igc2stl


IGC_CONTENT = (
    "HFDTE260626\n"
    "HFPLTPILOTINCHARGE:Katia Test\n"
    "B1234564800000N01100000EA0010001000\n"
    "B1335104800100N01100100EA0011001100\n"
)


class ServerStartupTests(unittest.TestCase):
    def test_local_startup_opens_browser_on_loopback(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            app, "ThreadingHTTPServer"
        ) as server, patch.object(app.webbrowser, "open") as browser:
            app.main()

        server.assert_called_once_with(("127.0.0.1", 8000), app.AppHandler)
        browser.assert_called_once_with("http://127.0.0.1:8000")
        server.return_value.server_close.assert_called_once()

    def test_render_startup_uses_public_interface_and_assigned_port(self):
        with patch.dict(
            os.environ, {"RENDER": "true", "PORT": "12345"}, clear=True
        ), patch.object(app, "ThreadingHTTPServer") as server, patch.object(
            app.webbrowser, "open"
        ) as browser:
            app.main()

        server.assert_called_once_with(("0.0.0.0", 12345), app.AppHandler)
        browser.assert_not_called()
        server.return_value.server_close.assert_called_once()


class UploadTests(unittest.TestCase):
    def test_render_uses_reduced_grid_without_changing_local_default(self):
        def fake_generate(points, output_directory, **kwargs):
            output_directory.mkdir(parents=True, exist_ok=True)
            terrain = output_directory / "terrain.stl"
            track = output_directory / "track.stl"
            terrain.write_bytes(b"terrain")
            track.write_bytes(b"track")
            return {"terrain_path": terrain, "track_path": track}

        with tempfile.TemporaryDirectory() as directory, patch.object(
            app, "OUTPUT_ROOT", Path(directory)
        ), patch.object(
            app.igc2stl, "generate_stl", side_effect=fake_generate
        ) as generate:
            with patch.dict(os.environ, {}, clear=True):
                app.handle_upload("track.igc", IGC_CONTENT.encode("ascii"))
                self.assertNotIn("grid", generate.call_args.kwargs)

            with patch.dict(os.environ, {"RENDER": "true"}, clear=True):
                app.handle_upload("track.igc", IGC_CONTENT.encode("ascii"))
                self.assertEqual(generate.call_args.kwargs["grid"], 160)

    def test_accepts_only_igc_files(self):
        with self.assertRaisesRegex(app.RequestError, r"\.igc"):
            app.handle_upload("track.txt", IGC_CONTENT.encode("ascii"))

    def test_rejects_non_igc_content(self):
        with self.assertRaisesRegex(app.RequestError, "dois registros GPS válidos"):
            app.handle_upload("track.igc", b"not an IGC track")

    def test_builds_plaque_lines_from_selected_igc_fields(self):
        _, metadata = igc2stl.parse_igc(IGC_CONTENT)
        options = app.normalize_plaque_options(
            {
                "enabled": True,
                "fields": ["pilot", "date", "duration", "distance"],
                "values": {
                    "pilot": "Katia Editada",
                    "date": "07/04/2026",
                    "duration": "01:25",
                    "distance": "42 km",
                },
                "include_custom": True,
                "custom_text": "Meu primeiro voo",
            }
        )

        self.assertEqual(metadata["pilot"], "Katia Test")
        self.assertEqual(metadata["date"], "06/26/2026")
        self.assertEqual(metadata["duration"], "01:00")
        self.assertGreater(float(metadata["distance"].split()[0]), 0)
        self.assertEqual(
            igc2stl.plaque_lines(metadata, options),
            [
                "PILOTO: Katia Editada",
                "DATA: 07/04/2026",
                "TEMPO: 01:25",
                "DISTÂNCIA: 42 km",
                "OUTRO: Meu primeiro voo",
            ],
        )

    def test_rejects_invalid_plaque_options(self):
        with self.assertRaisesRegex(app.RequestError, "campos selecionados"):
            app.normalize_plaque_options({"fields": [{"unexpected": "value"}]})
        with self.assertRaisesRegex(app.RequestError, "40 caracteres"):
            app.normalize_plaque_options({"custom_text": "x" * 41})
        with self.assertRaisesRegex(app.RequestError, "valores da plaquinha"):
            app.normalize_plaque_options({"values": {"pilot": "x" * 61}})

    def test_upload_generates_preview_and_download_routes(self):
        def fake_generate(points, output_directory, **kwargs):
            output_directory.mkdir(parents=True, exist_ok=True)
            terrain_path = output_directory / "terrain.stl"
            track_path = output_directory / "track.stl"
            terrain_path.write_bytes(b"terrain STL")
            track_path.write_bytes(b"track STL")
            self.assertEqual(kwargs["plate_lines"], ["PILOTO: Katia Test"])
            return {
                "dimensions_mm": [150.0, 100.0, 20.0],
                "watertight": True,
                "fix_count": len(points),
                "terrain_path": terrain_path,
                "track_path": track_path,
            }

        with tempfile.TemporaryDirectory() as directory:
            output_root = Path(directory)
            server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(app, "OUTPUT_ROOT", output_root), patch.object(
                    app.igc2stl,
                    "generate_stl",
                    side_effect=fake_generate,
                ):
                    connection = http.client.HTTPConnection(
                        "127.0.0.1",
                        server.server_port,
                        timeout=5,
                    )
                    connection.request(
                        "POST",
                        "/api/generate",
                        body=IGC_CONTENT.encode("ascii"),
                        headers={
                            "Content-Type": "application/octet-stream",
                            "Content-Length": str(len(IGC_CONTENT)),
                            "X-Filename": "local%20flight.igc",
                            "X-Plaque-Options": (
                                "%7B%22enabled%22%3Atrue%2C%22fields%22%3A"
                                "%5B%22pilot%22%5D%7D"
                            ),
                        },
                    )
                    response = connection.getresponse()
                    result = json.loads(response.read())
                    self.assertEqual(response.status, 200)
                    self.assertEqual(result["fix_count"], 2)
                    self.assertEqual(result["plaque_lines"], ["PILOTO: Katia Test"])

                    connection.request("GET", result["terrain_preview_url"])
                    preview = connection.getresponse()
                    self.assertEqual(preview.status, 200)
                    self.assertEqual(preview.read(), b"terrain STL")
                    self.assertIsNone(preview.getheader("Content-Disposition"))

                    connection.request("GET", result["track_preview_url"])
                    track = connection.getresponse()
                    self.assertEqual(track.status, 200)
                    self.assertEqual(track.read(), b"track STL")

                    connection.request("GET", result["download_url"])
                    download = connection.getresponse()
                    self.assertEqual(download.status, 200)
                    self.assertEqual(download.getheader("Content-Type"), "application/zip")
                    self.assertIn(
                        "attachment",
                        download.getheader("Content-Disposition"),
                    )
                    archive = zipfile.ZipFile(BytesIO(download.read()))
                    self.assertEqual(set(archive.namelist()), {"terrain.stl", "track.stl"})
                    self.assertEqual(archive.read("terrain.stl"), b"terrain STL")
                    self.assertEqual(archive.read("track.stl"), b"track STL")
                    connection.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


class IGCParsingTests(unittest.TestCase):
    def test_parses_valid_igc_gps_fixes(self):
        points = igc2stl.read_igc_text(IGC_CONTENT)
        self.assertEqual(points.shape, (2, 3))

    def test_generates_a_3d_printable_stl_with_a_nameplate(self):
        points, metadata = igc2stl.parse_igc(IGC_CONTENT)
        with tempfile.TemporaryDirectory() as directory:
            output_directory = Path(directory) / "model"
            with patch.object(
                igc2stl,
                "elevation_at",
                side_effect=lambda latitude, longitude, folder, tiles: (
                    latitude * 0 + 300
                ),
            ):
                result = igc2stl.generate_stl(
                    points,
                    output_directory,
                    elevation_cache=directory,
                    grid=12,
                    plate_lines=igc2stl.plaque_lines(
                        metadata,
                        {
                            "enabled": True,
                            "fields": ["pilot", "date", "duration", "distance"],
                            "include_custom": True,
                            "custom_text": "MEU VOO",
                        },
                    ),
                )

            terrain_path = result["terrain_path"]
            track_path = result["track_path"]
            self.assertTrue(terrain_path.is_file())
            self.assertTrue(track_path.is_file())
            self.assertGreater(terrain_path.stat().st_size, 0)
            self.assertGreater(track_path.stat().st_size, 0)
            self.assertEqual(result["fix_count"], 2)
            self.assertTrue(result["watertight"])


if __name__ == "__main__":
    unittest.main()
