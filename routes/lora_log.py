"""Routes that serve the plain-text LoRa heard-log (see lora_log.py).

Filip, 2026-12-13: the log itself does not have to be visible in OM, but Settings
needs one button that opens the stored day files. OM runs on a server and is
opened in a browser elsewhere, so "open the folder" becomes a small page listing
the day files, each opening as text/plain. Files also sit on disk for ssh.

Both pages are ordinary routes, so the existing session gate in app.py applies
(non-/api GET without a session -> redirect to /login); there is no exemption.
"""

import html
import os
import time

from flask import Blueprint, Response, abort, request, send_file, url_for

import lora_log

bp = Blueprint("lora_log", __name__)

_PAGE_CSS = """
body{font:14px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
     background:#111;color:#ddd;margin:24px}
h1{font-size:18px;margin:0 0 6px}
p{color:#999;margin:0 0 18px}
a{color:#4ade80}
table{border-collapse:collapse;min-width:520px}
th,td{padding:5px 14px 5px 0;text-align:left;border-bottom:1px solid #333}
th{color:#999;font-weight:600}
td.num{text-align:right}
.empty{color:#999;padding:16px 0}
"""


def _page(body):
    return Response(
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>LoRa logs</title><style>" + _PAGE_CSS + "</style></head><body>"
        + body + "</body></html>",
        content_type="text/html; charset=utf-8",
    )


def _size_text(size):
    if size < 1024:
        return f"{size} B"
    return f"{size / 1024:.1f} KB"


@bp.route("/lora-logs")
def lora_log_list():
    files = lora_log.list_files()
    # The OM UI is served through an ingress that passes its prefix in
    # X-Ingress-Path (the same header that becomes window.BASE_PATH), not in
    # WSGI SCRIPT_NAME — so url_for alone would produce /lora-logs/... and
    # break the link behind the prefix. Prepend the same prefix here.
    prefix = request.headers.get("X-Ingress-Path", "").rstrip("/")
    rows = []
    for entry in files:
        name = entry["name"]
        rows.append(
            "<tr><td><a href=\"{href}\">{name}</a></td>"
            "<td class=\"num\">{size}</td><td>{changed}</td></tr>".format(
                href=html.escape(prefix + url_for("lora_log.lora_log_file", name=name), quote=True),
                name=html.escape(name),
                size=html.escape(_size_text(entry["size"])),
                changed=html.escape(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry["mtime"]))),
            )
        )
    table = (
        "<table><thead><tr><th>File</th><th>Size</th><th>Last change</th></tr></thead>"
        "<tbody>" + "".join(rows) + "</tbody></table>"
    ) if rows else "<p class=\"empty\">No log files yet — nothing has been heard on a radio since the log was switched on.</p>"
    resp = _page(
        "<h1>LoRa heard logs</h1>"
        "<p>One plain-text file per local day, newest first. "
        "The files also sit on disk (DATA_DIR/lora-logs) for ssh.</p>"
        + table
    )
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    return resp


@bp.route("/lora-logs/<name>")
def lora_log_file(name):
    # Strict name only: no "..", no absolute paths, no other file types.
    if not lora_log.DAY_FILE_RE.match(name):
        abort(404)
    root = os.path.realpath(lora_log.LORA_LOG_DIR)
    path = os.path.realpath(os.path.join(root, name))
    # Resolve symlinks and refuse anything whose real path escaped the folder.
    if os.path.dirname(path) != root or not os.path.isfile(path):
        abort(404)
    # send_file streams (a busy day can be large) and serves it inline as
    # text/plain; charset=utf-8. The path above is already inside lora-logs.
    resp = send_file(path, mimetype="text/plain", download_name=name, conditional=True)
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    return resp
