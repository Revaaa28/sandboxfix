"""SandboxFix web app.

  GET  /                              single-page UI
  POST /api/run                       run the agent loop (multipart: task + file)
  GET  /api/artifacts/{run_id}/{fn}   download an output file
  GET  /healthz                       liveness + active sandbox backend

Artifacts are held in memory per run (demo scale); a production deployment
would stream them to Vultr Object Storage instead.
"""
import mimetypes
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response

from .agent import run_agent
from .sandbox import backend_name

app = FastAPI(title="SandboxFix", version="1.0.0")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# run_id -> {filename: bytes}
RUNS: dict[str, dict[str, bytes]] = {}


@app.get("/healthz")
def healthz():
    return {"status": "ok", "sandbox_backend": backend_name()}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/run")
def api_run(task: str = Form(...), file: UploadFile | None = File(None)):
    input_files: dict[str, bytes] = {}
    if file is not None and file.filename:
        input_files[Path(file.filename).name] = file.file.read()

    result = run_agent(task, input_files)
    RUNS[result["run_id"]] = result.pop("artifact_bytes")
    return result


@app.get("/api/artifacts/{run_id}/{filename}")
def download_artifact(run_id: str, filename: str):
    run = RUNS.get(run_id)
    if run is None or filename not in run:
        raise HTTPException(status_code=404, detail="artifact not found")
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return Response(
        content=run[filename],
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
