"""Printed-to-Text: upload a ZIP of photos of printed text, get TXT transcriptions back."""

import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, abort, jsonify, render_template, request, send_file

import ocr

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
JOBS_DIR = os.path.join(BASE_DIR, "jobs")

MAX_IMAGES = 100
MAX_ZIP_BYTES = 1024 * 1024 * 1024        # 1 GB upload limit
MAX_IMAGE_BYTES = 50 * 1024 * 1024        # per extracted image
MAX_TOTAL_UNCOMPRESSED = 3 * 1024 ** 3    # zip-bomb guard
JOB_TTL_SECONDS = 6 * 60 * 60             # delete job files after 6h
WORKERS = int(os.environ.get("OCR_WORKERS", "4"))

ALLOWED_MODELS = {"gpt-6.3-astra", "gpt-6.2-sol"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic", ".heif"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_ZIP_BYTES

jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()


# ---------------------------------------------------------------- helpers

def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def safe_stem(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name))[0]
    stem = re.sub(r"[^\w\-. ]+", "_", stem, flags=re.UNICODE).strip(" .") or "image"
    return stem[:120]


def cleanup_old_jobs():
    now = time.time()
    with jobs_lock:
        expired = [jid for jid, j in jobs.items() if now - j["created"] > JOB_TTL_SECONDS]
        for jid in expired:
            jobs.pop(jid, None)
    if os.path.isdir(JOBS_DIR):
        for name in os.listdir(JOBS_DIR):
            path = os.path.join(JOBS_DIR, name)
            if os.path.isdir(path) and now - os.path.getmtime(path) > JOB_TTL_SECONDS:
                shutil.rmtree(path, ignore_errors=True)


def extract_images(zip_path: str, dest: str) -> list[dict]:
    """Extract image files from the zip safely (no path traversal, size limits)."""
    with zipfile.ZipFile(zip_path) as zf:
        members = []
        total = 0
        for info in zf.infolist():
            name = info.filename
            base = os.path.basename(name)
            if info.is_dir() or not base or base.startswith(".") or "__MACOSX" in name:
                continue
            if os.path.splitext(base)[1].lower() not in IMAGE_EXTS:
                continue
            if info.file_size > MAX_IMAGE_BYTES:
                raise ValueError(f"'{base}' is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
            total += info.file_size
            if total > MAX_TOTAL_UNCOMPRESSED:
                raise ValueError("The ZIP content is too large once uncompressed.")
            members.append(info)

        if not members:
            raise ValueError("No image files (JPG, PNG, WEBP, TIFF, HEIC…) were found in the ZIP.")
        if len(members) > MAX_IMAGES:
            raise ValueError(f"The ZIP has {len(members)} images; the maximum is {MAX_IMAGES}.")

        members.sort(key=lambda i: natural_key(i.filename))
        items, used = [], set()
        for idx, info in enumerate(members):
            stem = safe_stem(info.filename)
            out_stem, n = stem, 2
            while out_stem.lower() in used:
                out_stem, n = f"{stem}_{n}", n + 1
            used.add(out_stem.lower())
            ext = os.path.splitext(info.filename)[1].lower()
            img_path = os.path.join(dest, f"{idx:03d}{ext}")
            with zf.open(info) as src, open(img_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            items.append({
                "source": info.filename,
                "txt_name": out_stem + ".txt",
                "path": img_path,
                "status": "pending",
                "rotation": None,
                "chars": 0,
                "error": None,
            })
        return items


def run_job(job_id: str, api_key: str, model: str):
    job = jobs[job_id]
    out_dir = os.path.join(JOBS_DIR, job_id, "txt")
    os.makedirs(out_dir, exist_ok=True)
    client = ocr.make_client(api_key)

    def work(item):
        if job["cancelled"]:
            item["status"] = "cancelled"
            return
        item["status"] = "processing"
        try:
            text, rotation = ocr.process_image(client, model, item["path"])
            with open(os.path.join(out_dir, item["txt_name"]), "w", encoding="utf-8") as f:
                f.write(text + "\n")
            item.update(status="done", rotation=rotation, chars=len(text))
        except Exception as e:  # noqa: BLE001 - report any failure per file
            msg = str(e)
            if "invalid_api_key" in msg or "Incorrect API key" in msg:
                job["cancelled"] = True
                job["error"] = "The OpenAI API key was rejected. Check it and try again."
            item.update(status="error", error=msg[:300])
        finally:
            with jobs_lock:
                job["completed"] += 1

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(work, job["items"]))

    # Build combined file + result zip
    done = [i for i in job["items"] if i["status"] == "done"]
    if done:
        combined = os.path.join(out_dir, "_all_transcriptions.txt")
        with open(combined, "w", encoding="utf-8") as out:
            for item in done:
                with open(os.path.join(out_dir, item["txt_name"]), encoding="utf-8") as f:
                    out.write(f"===== {item['source']} =====\n{f.read()}\n")
        zip_path = os.path.join(JOBS_DIR, job_id, "transcriptions.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(os.listdir(out_dir), key=natural_key):
                zf.write(os.path.join(out_dir, name), arcname=name)
        job["zip_path"] = zip_path

    # Remove the uploaded images; keep only the text output
    shutil.rmtree(os.path.join(JOBS_DIR, job_id, "images"), ignore_errors=True)
    job["status"] = "cancelled" if job["cancelled"] and not job.get("error") else "finished"


# ---------------------------------------------------------------- routes

@app.get("/")
def index():
    return render_template("index.html", max_images=MAX_IMAGES)


@app.post("/api/jobs")
def create_job():
    cleanup_old_jobs()
    api_key = (request.form.get("api_key") or "").strip()
    model = (request.form.get("model") or "gpt-6.3-astra").strip()
    upload = request.files.get("zipfile")

    if not api_key:
        return jsonify(error="Please paste your OpenAI API key."), 400
    if model not in ALLOWED_MODELS:
        return jsonify(error="Unsupported model."), 400
    if not upload or not upload.filename:
        return jsonify(error="Please choose a ZIP file."), 400

    job_id = uuid.uuid4().hex
    job_dir = os.path.join(JOBS_DIR, job_id)
    img_dir = os.path.join(job_dir, "images")
    os.makedirs(img_dir)
    zip_path = os.path.join(job_dir, "upload.zip")
    upload.save(zip_path)

    try:
        if not zipfile.is_zipfile(zip_path):
            raise ValueError("The uploaded file is not a valid ZIP archive.")
        items = extract_images(zip_path, img_dir)
    except (ValueError, zipfile.BadZipFile) as e:
        shutil.rmtree(job_dir, ignore_errors=True)
        return jsonify(error=str(e)), 400
    finally:
        if os.path.exists(zip_path):
            os.remove(zip_path)

    with jobs_lock:
        jobs[job_id] = {
            "id": job_id,
            "created": time.time(),
            "status": "running",
            "model": model,
            "items": items,
            "completed": 0,
            "cancelled": False,
            "error": None,
            "zip_path": None,
        }
    # The API key is only passed to the worker thread; it is never stored on disk.
    threading.Thread(target=run_job, args=(job_id, api_key, model), daemon=True).start()
    return jsonify(job_id=job_id, total=len(items))


def get_job(job_id: str) -> dict:
    job = jobs.get(job_id)
    if not job:
        abort(404)
    return job


@app.get("/api/jobs/<job_id>")
def job_status(job_id):
    job = get_job(job_id)
    return jsonify(
        status=job["status"],
        error=job["error"],
        total=len(job["items"]),
        completed=job["completed"],
        has_zip=bool(job["zip_path"]),
        items=[
            {k: i[k] for k in ("source", "txt_name", "status", "rotation", "chars", "error")}
            for i in job["items"]
        ],
    )


@app.post("/api/jobs/<job_id>/cancel")
def cancel_job(job_id):
    get_job(job_id)["cancelled"] = True
    return jsonify(ok=True)


@app.get("/api/jobs/<job_id>/download")
def download_zip(job_id):
    job = get_job(job_id)
    if not job["zip_path"]:
        abort(404)
    return send_file(job["zip_path"], as_attachment=True, download_name="transcriptions.zip")


@app.get("/api/jobs/<job_id>/txt/<int:index>")
def download_txt(job_id, index):
    job = get_job(job_id)
    if index < 0 or index >= len(job["items"]):
        abort(404)
    item = job["items"][index]
    path = os.path.join(JOBS_DIR, job_id, "txt", item["txt_name"])
    if item["status"] != "done" or not os.path.exists(path):
        abort(404)
    as_attachment = request.args.get("view") != "1"
    return send_file(path, mimetype="text/plain; charset=utf-8",
                     as_attachment=as_attachment, download_name=item["txt_name"])


@app.errorhandler(413)
def too_large(_e):
    return jsonify(error=f"Upload too large (max {MAX_ZIP_BYTES // 1024 ** 2} MB)."), 413


if __name__ == "__main__":
    os.makedirs(JOBS_DIR, exist_ok=True)
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5050")), debug=False, threaded=True)
