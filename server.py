"""Zero-dependency HTTP server for the Rental Property Market Analyzer."""

from __future__ import annotations

import argparse
import csv
import io
import json
import mimetypes
import os
import sys
import traceback
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from analyzer.service import analyze_address, parse_comps_csv, recompute_analysis
from analyzer.storage import (
    clear_cache,
    delete_saved_analysis,
    get_public_settings,
    get_saved_analysis,
    is_public_demo_mode,
    is_public_synthetic_mode,
    list_saved_analyses,
    save_analysis,
    save_settings,
)

ROOT_DIR = Path(__file__).resolve().parent
STATIC_DIR = ROOT_DIR / "static"


class AnalyzerHandler(BaseHTTPRequestHandler):
    server_version = "RentalAnalyzer/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        if os.environ.get("QUIET_SERVER") == "1":
            return
        sys.stderr.write(f"[server] {self.address_string()} - {format % args}\n")

    def _send_json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, content: bytes, content_type: str, status: int = 200, filename: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(content)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("Request payload too large (max 5 MB).")
        body = self.rfile.read(length).decode("utf-8")
        return json.loads(body) if body.strip() else {}

    def _serve_static(self, req_path: str) -> None:
        rel = req_path.lstrip("/") or "index.html"
        target = (STATIC_DIR / rel).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            target = STATIC_DIR / "index.html"
        if not target.is_file():
            self._send_json({"error": "Frontend assets not found."}, status=404)
            return
        mime, _ = mimetypes.guess_type(str(target))
        content_type = f"{mime}; charset=utf-8" if mime and mime.startswith(("text/", "application/javascript", "application/json")) else (mime or "application/octet-stream")
        self._send_bytes(target.read_bytes(), content_type)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/health":
                from analyzer.providers import is_homeharvest_available
                pub = get_public_settings()
                pub["homeharvest_available"] = is_homeharvest_available()
                self._send_json({"ok": True, "settings": pub})
                return
            if path == "/api/settings":
                from analyzer.providers import is_homeharvest_available
                pub = get_public_settings()
                pub["homeharvest_available"] = is_homeharvest_available()
                self._send_json(pub)
                return
            if is_public_demo_mode() and path.startswith("/api/saved"):
                self._send_json({"error": "Saved analyses are disabled in public demo mode."}, status=403)
                return
            if path == "/api/saved":
                self._send_json({"items": list_saved_analyses()})
                return
            if path.startswith("/api/saved/"):
                rec_id = path.split("/api/saved/", 1)[1].strip("/")
                doc = get_saved_analysis(rec_id)
                if not doc:
                    self._send_json({"error": "Saved analysis not found."}, status=404)
                    return
                self._send_json(doc)
                return
            if path.startswith("/api/"):
                self._send_json({"error": "Endpoint not found."}, status=404)
                return
            self._serve_static(path)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=500)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if is_public_demo_mode() and path in ("/api/settings", "/api/cache/clear", "/api/saved"):
                self._send_json({"error": "This action is disabled in public demo mode."}, status=403)
                return
            payload = self._read_json()

            if path == "/api/analyze":
                address = str(payload.get("address") or "").strip()
                report = analyze_address(
                    address=address,
                    overrides=payload.get("overrides"),
                    assumptions=payload.get("assumptions"),
                    manual_comps=payload.get("manual_comps"),
                    force_demo=is_public_synthetic_mode() or bool(payload.get("force_demo", False)),
                    bypass_cache=bool(payload.get("bypass_cache", False)),
                )
                self._send_json(report)
                return

            if path == "/api/recompute":
                report = recompute_analysis(payload)
                self._send_json(report)
                return

            if path == "/api/comps/parse-csv":
                csv_text = str(payload.get("csv_text") or "")
                comps = parse_comps_csv(csv_text)
                if not comps:
                    self._send_json({"error": "No valid comps found. Include at least a 'rent' column (and ideally address, beds, baths, sqft, distance)."}, status=400)
                    return
                self._send_json({"comps": comps, "count": len(comps)})
                return

            if path == "/api/comps/export-csv":
                comps = payload.get("comps") or []
                buf = io.StringIO()
                fields = [
                    "address", "status", "source", "distance_miles", "bedrooms", "bathrooms",
                    "square_footage", "property_type", "days_old", "rent", "total_adjustment",
                    "adjusted_rent", "rent_per_sqft", "similarity_score", "weight_pct",
                    "included", "is_outlier", "notes",
                ]
                writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                for c in comps:
                    writer.writerow(c)
                self._send_bytes(
                    buf.getvalue().encode("utf-8"),
                    "text/csv; charset=utf-8",
                    filename="direct_rental_comps.csv",
                )
                return

            if path == "/api/settings":
                updated = save_settings(payload)
                self._send_json(updated)
                return

            if path == "/api/cache/clear":
                removed = clear_cache()
                self._send_json({"cleared": removed, "settings": get_public_settings()})
                return

            if path == "/api/saved":
                saved = save_analysis(payload)
                self._send_json(saved, status=HTTPStatus.CREATED)
                return

            self._send_json({"error": "Endpoint not found."}, status=404)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=400)
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON body."}, status=400)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=500)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if is_public_demo_mode() and path.startswith("/api/saved"):
            self._send_json({"error": "Saved analyses are disabled in public demo mode."}, status=403)
            return
        if path.startswith("/api/saved/"):
            rec_id = path.split("/api/saved/", 1)[1].strip("/")
            deleted = delete_saved_analysis(rec_id)
            if not deleted:
                self._send_json({"error": "Saved analysis not found."}, status=404)
                return
            self._send_json({"deleted": True, "id": rec_id})
            return
        self._send_json({"error": "Endpoint not found."}, status=404)


def run_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    httpd = ThreadingHTTPServer((host, port), AnalyzerHandler)
    url = f"http://{host}:{port}"
    print(f"Rental Property Market Analyzer running at {url}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        httpd.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Rental Property Market Analyzer web app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open browser automatically")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, open_browser=args.open)


if __name__ == "__main__":
    main()
