"""The SandboxFix agent loop.

Plan -> generate code -> run it in the sandbox -> on failure, feed the
traceback back to the LLM and retry (max 3 attempts) -> explain.

Every step is recorded as a trace event so the UI (and the judges) can see
exactly what the agent did, what the sandbox contained, and verify the
outputs against their SHA-256 manifest.
"""
import hashlib
import os
import uuid

from . import llm
from .sandbox import get_sandbox

MAX_ATTEMPTS = 3
TIMEOUT_S = int(os.environ.get("SANDBOX_TIMEOUT_S", "30"))
MAX_FEEDBACK_CHARS = 2000
MAX_STREAM_CHARS = 4000

SYSTEM_PROMPT = """You are the code-writing engine of SandboxFix, a data-task agent.
You write a SINGLE self-contained Python script that solves the user's task.

Hard rules (the code runs inside a locked-down sandbox):
- Input files are in the current working directory (/work). Read them from there.
- Write every output file to the current working directory.
- Use ONLY pandas, matplotlib, and the Python standard library.
- NO network access (there is none), no subprocess/os.system, no environment secrets.
- Print short progress lines to stdout.
- Keep runtime well under 30 seconds.
- Reply with exactly one ```python code block and nothing else."""

EXPLAIN_SYSTEM = "You explain, briefly and concretely, what a data script did."


def _csv_preview(input_files):
    """Return (filename, header, first rows) for the first CSV input, if any."""
    for name, data in input_files.items():
        if name.lower().endswith(".csv"):
            text = data.decode("utf-8", "replace")
            lines = text.splitlines()
            header = lines[0] if lines else ""
            preview = "\n".join(lines[:6])
            return name, header, preview
    return None, "", ""


def _truncate(s, limit):
    if s is None:
        return ""
    return s if len(s) <= limit else s[:limit] + f"\n... [truncated, {len(s)} chars total]"


def run_agent(task, input_files):
    """Run the full loop. Returns a dict ready to serialize (plus raw bytes
    under the private key 'artifact_bytes', which the API layer stores for
    downloads and strips from the JSON response)."""
    run_id = uuid.uuid4().hex[:12]
    events = []
    sandbox = get_sandbox()

    csv_name, header, preview = _csv_preview(input_files)
    plan_msg = f"Task received. Inputs: {list(input_files) or 'none'}."
    if csv_name:
        plan_msg += f" CSV '{csv_name}' columns: {header}"
    events.append({"type": "plan", "message": plan_msg, "task": task})

    user_prompt = f"Task: {task}\n"
    if csv_name:
        user_prompt += (
            f"\nInput file: {csv_name}\nColumns (header row): {header}\n"
            f"First rows:\n{preview}\n"
        )
    elif input_files:
        names = ", ".join(input_files)
        user_prompt += f"\nInput files available in the working directory: {names}\n"
    user_prompt += "\nWrite the Python script now."

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    status = "failed"
    attempts = 0
    last_code = ""
    final_result = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        attempts = attempt
        reply = llm.chat(messages)
        code = llm.extract_code(reply)
        last_code = code
        events.append({"type": "code", "attempt": attempt, "code": code})

        result = sandbox.run(code, input_files, timeout_s=TIMEOUT_S)
        final_result = result
        events.append({
            "type": "run",
            "attempt": attempt,
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "duration_s": result.duration_s,
            "stdout": _truncate(result.stdout, MAX_STREAM_CHARS),
            "stderr": _truncate(result.stderr, MAX_STREAM_CHARS),
            "artifacts": sorted(result.artifacts),
        })

        if result.exit_code == 0 and not result.timed_out:
            status = "success"
            break

        if attempt < MAX_ATTEMPTS:
            reason = (
                f"timed out after {TIMEOUT_S}s"
                if result.timed_out
                else f"exited with code {result.exit_code}"
            )
            events.append({
                "type": "retry",
                "attempt": attempt + 1,
                "reason": f"Attempt {attempt} {reason}; feeding the error back to the model.",
            })
            feedback = (
                f"Your script {reason}. stderr (truncated):\n"
                f"{_truncate(result.stderr, MAX_FEEDBACK_CHARS)}\n"
                f"stdout (truncated):\n{_truncate(result.stdout, 1000)}\n"
                "Fix the problem and reply with the complete corrected script "
                "in one ```python block."
            )
            messages.append({"role": "assistant", "content": reply})
            messages.append({"role": "user", "content": feedback})

    events.append({"type": "final", "status": status, "attempts": attempts})

    artifact_bytes = final_result.artifacts if final_result else {}
    manifest = [
        {
            "filename": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            "url": f"/api/artifacts/{run_id}/{name}",
        }
        for name, data in sorted(artifact_bytes.items())
    ]

    explanation = ""
    if status == "success":
        try:
            explanation = llm.chat([
                {"role": "system", "content": EXPLAIN_SYSTEM},
                {"role": "user", "content": (
                    f"Summarize in 2-3 sentences what was accomplished. "
                    f"Task: {task}\nFinal code:\n```python\n{last_code}\n```\n"
                    f"Artifacts produced: {[m['filename'] for m in manifest]}"
                )},
            ]).strip()
        except Exception as exc:  # explanation is best-effort, never fatal
            explanation = f"(explanation unavailable: {exc})"
        events.append({"type": "explanation", "text": explanation})

    return {
        "run_id": run_id,
        "status": status,
        "attempts": attempts,
        "explanation": explanation,
        "events": events,
        "code": last_code,
        "artifacts": manifest,
        "artifact_bytes": artifact_bytes,
    }
