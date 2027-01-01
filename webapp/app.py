"""authortools.hyrumjones.com: a home page listing every tool, an upload
page that converts an Obsidian vault to EPUB and/or PDF, and import pages
that turn an EPUB or a Scrivener project into a vault.

Run locally:   flask --app 'webapp.app:create_app()' run
In production: gunicorn 'webapp.app:create_app()', one process; see deploy/DEPLOY.md.

Settings come from environment variables (defaults in brackets):
  AUTHORTOOLS_DATA_DIR   where job folders live [./authortools-data]
  AUTHORTOOLS_MAX_UPLOAD_MB  largest upload accepted [50]
  AUTHORTOOLS_WORKERS    conversions run at once [1]
"""

import importlib.util
import io
import json
import os
import zipfile
from pathlib import Path
from urllib.parse import unquote

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for

from webapp.jobs import JobQueue, Limits, QueueFull, wait_label
from webapp.safezip import UploadError, save_files
from webapp.uploads import PieceOutOfOrder, UploadGone, UploadStore

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_TEMPLATE = REPO_ROOT / "vault-template"
STATIC = Path(__file__).resolve().parent / "static"
MAX_FOLDER_FILES = 5000


def pdf_available() -> bool:
    return all(importlib.util.find_spec(m) for m in ("weasyprint", "pymupdf"))


# Output formats a vault can be converted to, in the order they're offered.
FORMATS = {
    "epub": {"label": "EPUB e-book", "hint": "for Kindle, Apple Books, Kobo and other readers",
             "mimetype": "application/epub+zip"},
    "pdf": {"label": "Print PDF", "hint": "with part pages, drop caps and running headers",
            "mimetype": "application/pdf"},
    "docx": {"label": "Word document (.docx)",
             "hint": "laid out like the print PDF; opens in Word, Google Docs, LibreOffice and Pages",
             "mimetype": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
}
DOWNLOAD_MIMETYPES = {**{k: v["mimetype"] for k, v in FORMATS.items()}, "vault": "application/zip"}

# "Bring your work in" tools: each turns an upload into a vault.
IMPORTS = {
    "epub": {"name": "EPUB → Obsidian", "noun": "EPUB"},
    "scrivener": {"name": "Scrivener → Obsidian", "noun": "Scrivener project"},
}
MAX_FIELD = 200  # title/author box length
COVER_MIMETYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                   ".gif": "image/gif", ".webp": "image/webp"}


def available_formats() -> list:
    return [f for f in FORMATS if f != "pdf" or pdf_available()]


def tool_groups() -> list:
    convert = lambda fmt: url_for("convert_form", fmt=fmt)
    return [
        {"title": "Start here", "tools": [
            {"name": "Starter vault", "href": url_for("starter_vault"), "badge": "Download",
             "desc": "A ready-made Obsidian vault set up for these tools. Unzip it, open it in "
                     "Obsidian and start writing."},
        ]},
        {"title": "Convert your Obsidian book", "tools": [
            {"name": "Obsidian → EPUB", "href": convert("epub"),
             "desc": "Turn your Obsidian book vault into an e-book for Kindle, Apple Books, Kobo and other readers."},
            {"name": "Obsidian → PDF", "href": convert("pdf") if pdf_available() else None,
             "desc": "A print-ready PDF with part pages, drop caps and running headers."},
            {"name": "Obsidian → Word", "href": convert("docx"),
             "desc": "A .docx laid out like the print PDF, to fine-tune in Word, Google Docs, LibreOffice "
                     "or Pages and export your own PDF."},
        ]},
        {"title": "Bring your work in", "tools": [
            {"name": IMPORTS["scrivener"]["name"], "href": url_for("import_form", source="scrivener"),
             "desc": "Move a Scrivener project into an Obsidian vault, with its parts, chapters "
                     "and scenes, ready to keep writing and to convert."},
            {"name": IMPORTS["epub"]["name"], "href": url_for("import_form", source="epub"),
             "desc": "Pull a published e-book back into a vault you can keep writing in."},
        ]},
    ]


def hour_chart(hours: list) -> dict:
    """Geometry for the jobs-per-hour bar chart (one bar per hour, oldest
    first), drawn as server-side SVG so it needs no script and no inline CSS."""
    width, height, gap, radius = 480, 120, 2, 4
    top = max([h["ok"] + h["failed"] for h in hours] + [1])
    slot = width / len(hours)
    bars = []
    for i, h in enumerate(hours):
        total = h["ok"] + h["failed"]
        x, w = i * slot + gap / 2, slot - gap
        bar_h = height * total / top
        y = height - bar_h
        r = min(radius, bar_h, w / 2)
        path = (f"M{x:.1f},{height} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
                f"H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{height} Z") if total else ""
        ago = len(hours) - i
        when = "in the last hour" if ago == 1 else f"{ago - 1} to {ago} hours ago"
        tip = f"{total} job{'' if total == 1 else 's'} {when}" + (f" ({h['failed']} failed)" if h["failed"] else "")
        bars.append({"x": round(i * slot, 1), "w": round(slot, 1), "path": path, "tip": tip, "total": total,
                     "failed": h["failed"], "when": when})
    return {"width": width, "height": height, "top": top, "bars": bars}


def create_app(data_dir=None, limits: Limits | None = None, workers=None) -> Flask:
    app = Flask(__name__)
    max_mb = int(os.environ.get("AUTHORTOOLS_MAX_UPLOAD_MB", "50"))
    app.config["MAX_CONTENT_LENGTH"] = max_mb * 2**20
    app.config["MAX_FORM_PARTS"] = MAX_FOLDER_FILES + 20  # a picked folder sends one part per file
    data_dir = Path(data_dir or os.environ.get("AUTHORTOOLS_DATA_DIR", "authortools-data"))
    jobs = JobQueue(data_dir, limits or Limits(),
                    workers=workers or int(os.environ.get("AUTHORTOOLS_WORKERS", "1")))
    app.extensions["jobs"] = jobs
    uploads = UploadStore(data_dir / "uploads", max_bytes=max_mb * 2**20, max_files=MAX_FOLDER_FILES)
    app.extensions["uploads"] = uploads
    starter_zip = {}

    def form(selected=None, error=None, status=200):
        offered = available_formats()
        selected = [f for f in (selected or ["epub"]) if f in offered] or ["epub"]
        return render_template("convert.html", formats={f: FORMATS[f] for f in offered},
                               selected=selected, max_mb=max_mb, error=error), status

    @app.get("/")
    def home():
        return render_template("home.html", groups=tool_groups())

    @app.get("/convert")
    def convert_form():
        return form(request.args.getlist("fmt"))

    # Old single-format addresses keep working.
    @app.get("/<any(epub, pdf, docx):fmt>")
    def old_form(fmt):
        return redirect(url_for("convert_form", fmt=fmt), code=301)

    @app.post("/convert")
    def convert_upload():
        formats = [f for f in available_formats() if f in request.form.getlist("formats")]
        if not formats:
            return form(error="Tick at least one format to make.", status=400)
        folder = [f for f in request.files.getlist("files") if f.filename]
        upload = request.files.get("vault")
        upload_id = request.form.get("upload_id", "")
        if upload_id:
            if job_id := uploads.job_for(upload_id):
                return redirect(url_for("job_page", job_id=job_id), code=303)
            as_zip = request.form.get("upload_kind") == "zip"
            def save(job_dir):
                uploads.claim(upload_id, job_dir / ("upload.zip" if as_zip else "vault"), as_zip)
        elif folder:
            def save(job_dir):
                save_files(folder, job_dir / "vault", max_bytes=jobs.limits.max_unzipped_bytes,
                           max_files=MAX_FOLDER_FILES)
        elif upload and upload.filename:
            if not upload.filename.lower().endswith(".zip"):
                return form(formats, "Upload your vault as a .zip file, or pick the vault folder.", 400)
            def save(job_dir):
                upload.save(job_dir / "upload.zip")
        else:
            return form(formats, "Pick your vault folder (or a .zip of it) first.", 400)
        try:
            job_id = jobs.submit(formats, save)
        except UploadError as e:
            return form(formats, str(e), 400)
        except QueueFull:
            return form(formats, "The converter is busy right now. Try again in a few minutes.", 503)
        if upload_id:
            uploads.finished(upload_id, job_id)
        return redirect(url_for("job_page", job_id=job_id), code=303)

    def import_page(source, error=None, status=200, title="", author=""):
        return render_template("import.html", source=source, tool=IMPORTS[source], max_mb=max_mb,
                               error=error, title=title, author=author), status

    @app.get("/import/<any(epub, scrivener):source>")
    def import_form(source):
        return import_page(source)

    @app.post("/import/<any(epub, scrivener):source>")
    def import_upload(source):
        title = request.form.get("title", "").strip()[:MAX_FIELD]
        author = request.form.get("author", "").strip()[:MAX_FIELD]
        folder = [f for f in request.files.getlist("files") if f.filename]
        upload = request.files.get("book")
        upload_id = request.form.get("upload_id", "") if source == "scrivener" else ""
        options = json.dumps({"source": source, "title": title, "author": author})
        page = lambda msg, code: import_page(source, msg, code, title, author)
        if source == "epub":
            if not (upload and upload.filename):
                return page("Choose your .epub file first.", 400)
            if not upload.filename.lower().endswith(".epub"):
                return page("That isn't an .epub file.", 400)
            def save(job_dir):
                upload.save(job_dir / "upload.epub")
                (job_dir / "options.json").write_text(options, encoding="utf-8")
        elif upload_id:
            if job_id := uploads.job_for(upload_id):
                return redirect(url_for("job_page", job_id=job_id), code=303)
            as_zip = request.form.get("upload_kind") == "zip"
            def save(job_dir):
                uploads.claim(upload_id, job_dir / ("upload.zip" if as_zip else "vault"), as_zip)
                (job_dir / "options.json").write_text(options, encoding="utf-8")
        elif folder:
            def save(job_dir):
                save_files(folder, job_dir / "vault", max_bytes=jobs.limits.max_unzipped_bytes,
                           max_files=MAX_FOLDER_FILES)
                (job_dir / "options.json").write_text(options, encoding="utf-8")
        elif upload and upload.filename:
            if not upload.filename.lower().endswith(".zip"):
                return page("Upload a .zip of your .scriv folder, or pick the folder itself.", 400)
            def save(job_dir):
                upload.save(job_dir / "upload.zip")
                (job_dir / "options.json").write_text(options, encoding="utf-8")
        else:
            return page("Pick your .scriv folder (or a .zip of it) first.", 400)
        try:
            job_id = jobs.submit(["vault"], save, extra={"source": source})
        except UploadError as e:
            return page(str(e), 400)
        except QueueFull:
            return page("The converter is busy right now. Try again in a few minutes.", 503)
        if upload_id:
            uploads.finished(upload_id, job_id)
        return redirect(url_for("job_page", job_id=job_id), code=303)

    # Resumable uploads (see uploads.py): start one, then send pieces.
    @app.post("/uploads")
    def upload_start():
        try:
            return jsonify(id=uploads.start())
        except UploadError as e:
            return jsonify(error=str(e)), 503

    @app.post("/uploads/<upload_id>")
    def upload_piece(upload_id):
        try:
            offset = int(request.headers.get("X-Offset", ""))
        except ValueError:
            return jsonify(error="Missing X-Offset."), 400
        path = unquote(request.headers.get("X-File-Path", ""))
        try:
            have = uploads.put(upload_id, path, offset, request.get_data(cache=False))
        except UploadGone as e:
            return jsonify(error=str(e)), 404
        except PieceOutOfOrder as e:
            return jsonify(error=str(e), have=e.have), 409
        except UploadError as e:
            return jsonify(error=str(e)), 400
        return jsonify(have=have)

    @app.get("/jobs/<job_id>")
    def job_page(job_id):
        st = jobs.status(job_id)
        if st is None:
            abort(404)
        return render_template("job.html", job_id=job_id, st=st, formats=FORMATS, imports=IMPORTS,
                               position=jobs.position(job_id),
                               wait=wait_label(jobs.wait_before(job_id)),
                               keep_minutes=jobs.limits.keep_seconds // 60)

    @app.get("/jobs/<job_id>/<any(epub, pdf, docx, vault):fmt>")
    def job_download(job_id, fmt):
        path = jobs.output_path(job_id, fmt)
        if path is None:
            abort(404)
        return send_file(path, mimetype=DOWNLOAD_MIMETYPES[fmt], as_attachment=True,
                         download_name=path.name)

    @app.get("/jobs/<job_id>/cover")
    def job_cover(job_id):
        path = jobs.output_path(job_id, "cover")
        if path is None or path.suffix not in COVER_MIMETYPES:
            abort(404)
        return send_file(path, mimetype=COVER_MIMETYPES[path.suffix])

    @app.get("/starter-vault.zip")
    def starter_vault():
        if "data" not in starter_zip:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for f in sorted(VAULT_TEMPLATE.rglob("*")):
                    if f.is_file():
                        zf.write(f, Path("My Book") / f.relative_to(VAULT_TEMPLATE))
            starter_zip["data"] = buf.getvalue()
        return send_file(io.BytesIO(starter_zip["data"]), mimetype="application/zip",
                         as_attachment=True, download_name="starter-vault.zip")

    @app.context_processor
    def site_status():
        tabs = [("Home", url_for("home")), ("Convert", url_for("convert_form")),
                ("Scrivener", url_for("import_form", source="scrivener")),
                ("EPUB", url_for("import_form", source="epub"))]
        return {"site_status": jobs.snapshot(), "tabs": tabs}

    # The installable app (PWA). The service worker must be served from the root
    # so it can cover every page.
    @app.get("/manifest.webmanifest")
    def web_manifest():
        return send_file(STATIC / "manifest.webmanifest", mimetype="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        resp = send_file(STATIC / "sw.js", mimetype="text/javascript")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/offline")
    def offline():
        return render_template("offline.html")

    @app.get("/queue")
    def queue_counts():
        resp = app.json.response(jobs.snapshot())
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/status")
    def status_page():
        stats = jobs.stats()
        return render_template("status.html", stats=stats, chart=hour_chart(stats["hours"]))

    @app.get("/healthz")
    def healthz():
        return "ok"

    @app.errorhandler(413)
    def too_large(_):
        msg = f"That upload is over the {max_mb} MB limit (or has too many files)."
        source = request.path.rstrip("/").rsplit("/", 1)[-1]
        if request.path.startswith("/import/") and source in IMPORTS:
            return import_page(source, msg, 413)
        return form(error=msg, status=413)

    @app.errorhandler(404)
    def not_found(_):
        return render_template("message.html", title="Not found",
                               text="That page doesn't exist, or the file has already been deleted."), 404

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        return resp

    return app
