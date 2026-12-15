# Printed to Text

A small Flask web app: upload a ZIP of photos of printed text (up to 100 images) and get one `.txt`
transcription per photo, plus a combined `_all_transcriptions.txt`, all bundled in a ZIP.

## How it works

1. The ZIP is extracted safely: only image files, no path traversal, with size limits.
2. For each photo:
   - the EXIF orientation tag from the camera is applied;
   - an OpenAI vision model checks whether the text is sideways or upside down, and the image is
     rotated 0°, 90°, 180° or 270° to make it upright;
   - the upright image is transcribed by the model, keeping its paragraphs, columns and language.
3. Photos are processed in parallel (4 workers by default; set `OCR_WORKERS` to change it). The page
   shows live progress, and you can view or download each TXT file or the whole ZIP.

Your OpenAI API key is pasted in the page. It stays in server memory for the job only and is never
written to disk. You can choose to remember it in your browser's localStorage.

## Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Then open http://127.0.0.1:5050.

Supported formats: JPG, PNG, WEBP, TIFF, BMP, GIF and HEIC/HEIF.
Uploaded images are deleted when a job finishes. Text results are removed after 6 hours.
