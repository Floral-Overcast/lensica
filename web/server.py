#!/usr/bin/env python3
"""Lensica web MVP: one app, served publicly at lensica.floralovercast.com.

Serves the landing, test wizard (+QR), target viewer (ES5), session upload +
ingestion, profile pages, library, and try-a-look. Binds 0.0.0.0:8080.

    python3 web/server.py            # or: uvicorn web.server:app --host 0.0.0.0 --port 8080
"""
import asyncio
import io
import json
import os
import sys

import qrcode
import qrcode.image.svg
from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import (HTMLResponse, JSONResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from web.app import benchy, ingestion, looks, lutlib, profiles, viewer  # noqa: E402

app = FastAPI(title="Lensica")
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))


def _asset_ver():
    """Cache-busting tag for versioned static links (CSS/JS). Computed once at
    startup: short git sha if available, else the app.css mtime. Keeps a stale
    Cloudflare cache from pairing new HTML with old CSS after a deploy."""
    try:
        import subprocess
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, timeout=2)
        if sha.returncode == 0 and sha.stdout.strip():
            return sha.stdout.strip()
    except Exception:
        pass
    try:
        return str(int(os.path.getmtime(os.path.join(HERE, "static/css/app.css"))))
    except OSError:
        return "0"


templates.env.globals["asset_ver"] = _asset_ver()

NAV = [("/", "Home"), ("/wizard", "Test"), ("/upload", "Upload"),
       ("/library", "Library"), ("/luts", "LUTs"), ("/try", "Try")]


def page(request, name, **ctx):
    ctx.update({"nav": NAV, "path": request.url.path})
    return templates.TemplateResponse(request, name, ctx)


# ---------------- pages ----------------
@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    return page(request, "landing.html", benchy_looks=benchy.looks(),
                benchy_credit=benchy.CREDIT, benchy_note=benchy.NOTE)


@app.get("/cuts/benchy/{fname}")
def benchy_image(fname: str):
    slug = os.path.splitext(os.path.basename(fname))[0]
    path = benchy.image_path(slug)
    if not path:
        return Response("not found", status_code=404)
    with open(path, "rb") as f:
        data = f.read()
    return Response(data, media_type="image/jpeg",
                    headers={"Cache-Control": "max-age=86400"})


@app.get("/wizard", response_class=HTMLResponse)
def wizard(request: Request):
    displays = sorted(viewer.cut.DISPLAYS.items())
    return page(request, "wizard.html", displays=displays, frames=viewer.order())


@app.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request, session: str = ""):
    # Preselect the stimulus resolution from the display the user already picked
    # in the wizard (carried on the session), so they never re-enter raw pixels.
    displays = sorted(viewer.cut.DISPLAYS.items())
    sel = ""
    has_photo = False
    folder = ingestion.session_folder(session) if session else None
    if folder:
        man = ingestion.read_manifest(folder)
        has_photo = bool(man.get("device_photo"))
        dkey = man.get("display")
        if dkey in viewer.cut.DISPLAYS:
            w, h = viewer.cut.DISPLAYS[dkey]
            sel = f"{w}x{h}"
    return page(request, "upload.html", displays=displays, sel=sel,
                frames=viewer.order(), has_photo=has_photo)


@app.get("/library", response_class=HTMLResponse)
def library(request: Request):
    return page(request, "library.html", profiles=profiles.list_profiles(),
                dirs=profiles.existing_dirs())


@app.get("/profile/{pid}", response_class=HTMLResponse)
def profile(request: Request, pid: str):
    prof = profiles.get_profile(pid)
    if not prof:
        return HTMLResponse("<h1>404</h1>profile not found", status_code=404)
    sections = profiles.render_sections(prof)
    return page(request, "profile.html", prof=prof, sections=sections,
                tip_js=profiles.TIP_JS)


@app.get("/try", response_class=HTMLResponse)
def try_page(request: Request):
    return page(request, "try.html", looks=looks.list_looks())


@app.get("/luts", response_class=HTMLResponse)
def luts_page(request: Request):
    return page(request, "luts.html", luts=lutlib.list_luts())


@app.get("/luts/download/{lut_id}")
def lut_download(lut_id: str):
    path = lutlib.cube_path(lut_id)
    if not path:
        return Response("not found", status_code=404)
    with open(path, "rb") as f:
        data = f.read()
    return Response(data, media_type="text/plain; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{lutlib.cube_filename(lut_id)}"'})


@app.get("/luts/preview/{fname}")
def lut_preview(fname: str):
    path = lutlib.preview_path(fname)
    if not path:
        return Response("not found", status_code=404)
    with open(path, "rb") as f:
        data = f.read()
    return Response(data, media_type="image/jpeg",
                    headers={"Cache-Control": "max-age=86400"})


# ---------------- QR ----------------
@app.get("/api/qr")
def qr(data: str):
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=11, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml")


# ---------------- target viewer (ES5) ----------------
@app.get("/viewer", response_class=HTMLResponse)
def viewer_index():
    return HTMLResponse(viewer.INDEX)


@app.get("/viewer/view", response_class=HTMLResponse)
def viewer_view():
    return HTMLResponse(viewer.VIEW)


@app.get("/viewer/save", response_class=HTMLResponse)
def viewer_save():
    return HTMLResponse(viewer.SAVE)


@app.get("/viewer/cut/{label}/{fname}")
def viewer_cut(label: str, fname: str):
    try:
        outdir = viewer.ensure(label)
    except ValueError:
        return Response("bad resolution", status_code=404)
    if fname == "all.zip":
        data = viewer.zip_bytes(outdir, label)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="lensica-{label}.zip"'})
    path = os.path.join(outdir, os.path.basename(fname))
    if not os.path.exists(path):
        return Response("not found", status_code=404)
    is_json = fname.endswith(".json")
    with open(path, "rb") as f:
        data = f.read()
    return Response(data, media_type="application/json" if is_json else "image/png",
                    headers={"Cache-Control": "no-store" if is_json else "max-age=86400"})


# ---------------- session (created up front from the wizard) ----------------
@app.post("/api/session")
async def api_session(session: str = "", body: str = "", lens: str = "",
                      display: str = ""):
    """Create or update a session with the gear + display the user entered in
    step 1 of the wizard, independent of the (optional) rig photo. This is what
    carries body/lens/display into the manifest and lets upload preselect the
    stimulus resolution."""
    folder = ingestion.session_folder(session) if session else None
    if folder:
        sid = session
    else:
        sid, folder = ingestion.new_session()
    rig = " + ".join(x for x in (body.strip(), lens.strip()) if x)
    ingestion.write_manifest(folder, name=rig or None,
                             body=body.strip() or None, lens=lens.strip() or None,
                             display=display.strip() or None)
    return {"session": sid}


# ---------------- device photo (rig snapshot) ----------------
@app.post("/api/device-photo")
async def api_device_photo(photo: UploadFile, session: str = "",
                           body: str = "", lens: str = "", display: str = ""):
    folder = ingestion.session_folder(session) if session else None
    if folder:
        sid = session
    else:
        sid, folder = ingestion.new_session()
    data = await photo.read()
    name = ingestion.safe_name(photo.filename)
    ok, reason, stored = ingestion.save_device_photo(folder, name, data)
    if not ok:
        return JSONResponse({"error": reason}, status_code=400)
    rig = " + ".join(x for x in (body.strip(), lens.strip()) if x)
    ingestion.write_manifest(folder, device_photo=stored, name=rig or None,
                             body=body.strip() or None, lens=lens.strip() or None,
                             display=display.strip() or None)
    return {"session": sid, "stored": stored}


@app.get("/api/device-photo/{sid}")
def get_device_photo(sid: str):
    folder = ingestion.session_folder(sid)
    if not folder:
        return Response("not found", status_code=404)
    path = ingestion.device_photo_path(folder)
    if not path:
        return Response("not found", status_code=404)
    ext = path.rsplit(".", 1)[-1].lower()
    media = "image/png" if ext == "png" else ("image/tiff" if ext in ("tif", "tiff") else "image/jpeg")
    with open(path, "rb") as f:
        data = f.read()
    return Response(data, media_type=media, headers={"Cache-Control": "max-age=3600"})


# ---------------- upload + ingestion ----------------
@app.post("/api/upload")
async def api_upload(files: list[UploadFile], session: str = ""):
    folder = ingestion.session_folder(session) if session else None
    if folder:
        sid = session
    else:
        sid, folder = ingestion.new_session()
    accepted, rejected = [], []
    for f in files:
        data = await f.read()
        name = ingestion.safe_name(f.filename)
        ok, reason = ingestion.validate(name, data)
        if not ok:
            rejected.append({"name": name, "reason": reason})
            continue
        with open(os.path.join(folder, name), "wb") as out:
            out.write(data)
        accepted.append({"name": name, "reason": reason})
    return {"session": sid, "accepted": accepted, "rejected": rejected}


@app.get("/api/ingest/{sid}")
async def api_ingest(sid: str, size: str = ingestion.DEFAULT_SIZE):
    folder = ingestion.session_folder(sid)
    if not folder:
        return JSONResponse({"error": "unknown session"}, status_code=404)

    async def gen():
        cmd = ingestion.run_session_cmd(folder, size)
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace")
            v = ingestion.parse_line(line)
            if v is not None:
                yield "data: " + json.dumps(v) + "\n\n"
        await proc.wait()
        yield "data: " + json.dumps({"done": True}) + "\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------- try a look ----------------
@app.post("/api/try")
async def api_try(look: str, photo: UploadFile):
    data = await photo.read()
    name = ingestion.safe_name(photo.filename)
    # apply_look decodes with OpenCV only, which reads a raw file's embedded
    # thumbnail at best
    if name.lower().rsplit(".", 1)[-1] in ingestion.RAW_EXT:
        return JSONResponse({"error": "raw files can't be previewed here, export a "
                             "JPEG or TIFF and upload that"}, status_code=400)
    ok, reason = ingestion.validate(name, data)
    if not ok:
        return JSONResponse({"error": reason}, status_code=400)
    try:
        result = await asyncio.to_thread(looks.apply_look, look, data)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        del data  # session-only: nothing kept on disk
    return result


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
