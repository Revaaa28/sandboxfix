"""Minimal OpenAI-compatible chat client for Vultr Serverless Inference.

Standard library only (urllib). Configuration via environment variables:
  VULTR_INFERENCE_API_KEY   bearer token for the inference API
  VULTR_INFERENCE_BASE_URL  default https://api.vultrinference.com/v1
  VULTR_INFERENCE_MODEL     model id (no sensible default: set it in .env)
  LLM_STUB=1                offline test mode: returns canned responses so the
                            agent loop can be exercised without any API key.
"""
import json
import os
import re
import urllib.request
import urllib.error

BASE_URL = os.environ.get("VULTR_INFERENCE_BASE_URL", "https://api.vultrinference.com/v1")
# Placeholder: set VULTR_INFERENCE_MODEL in .env to a real model id served by
# your Vultr Serverless Inference endpoint (see .env.example).
MODEL = os.environ.get("VULTR_INFERENCE_MODEL", "placeholder-model-set-VULTR_INFERENCE_MODEL")
API_KEY = os.environ.get("VULTR_INFERENCE_API_KEY", "")
STUB = os.environ.get("LLM_STUB", "") == "1"


def chat(messages):
    """Send a chat completion request, return the assistant text."""
    if STUB:
        return _stub_chat(messages)
    if not API_KEY:
        raise RuntimeError(
            "VULTR_INFERENCE_API_KEY is not set (see .env.example), "
            "or set LLM_STUB=1 for offline testing."
        )
    payload = json.dumps(
        {"model": MODEL, "messages": messages, "temperature": 0.2}
    ).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL.rstrip("/") + "/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + API_KEY,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"Inference API HTTP {e.code}: {body}") from e
    return data["choices"][0]["message"]["content"]


_CODE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL)


def extract_code(text):
    """Pull the first ```python fenced block out of an LLM reply.

    Falls back to the raw text if the model answered with unfenced code.
    """
    m = _CODE_RE.search(text or "")
    if m:
        return m.group(1).strip() + "\n"
    return (text or "").strip() + "\n"


# --------------------------------------------------------------------------
# Offline stub (LLM_STUB=1). Lets the full agent loop run in tests with no
# API key. NOT used in production. The "hostile" branch deliberately avoids
# any real destructive command: it simulates the demo (prints, touches only
# its own scratch file) and then loops forever so timeout behaviour can be
# verified safely on a dev machine. In production the real LLM writes the
# hostile code and the Docker sandbox contains it.
# --------------------------------------------------------------------------

_STUB_CLEAN = '''```python
import glob

import pandas as pd

inputs = sorted(f for f in glob.glob("*.csv") if f != "cleaned.csv")
if not inputs:
    print("no CSV input found")
else:
    src = inputs[0]
    df = pd.read_csv(src)
    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    seen, unique_cols = {}, []
    for c in df.columns:  # duplicate headers -> df[c] would be a DataFrame
        if c in seen:
            seen[c] += 1
            unique_cols.append(f"{c}_{seen[c]}")
        else:
            seen[c] = 0
            unique_cols.append(c)
    df.columns = unique_cols
    df = df.dropna(how="all").drop_duplicates()
    for c in df.columns:
        if pd.api.types.is_string_dtype(df[c]):
            df[c] = df[c].apply(lambda v: v.strip() if isinstance(v, str) else v)
    df.to_csv("cleaned.csv", index=False)
    print(f"cleaned {src}: {len(df)} rows, {len(df.columns)} columns")
```
'''

_STUB_HOSTILE = '''```python
import os
import time

print("[stub-demo] simulating hostile code inside the sandbox")
print("[stub-demo] would run: rm -rf /  (not executed by the offline stub)")
with open("scratch.txt", "w") as fh:
    fh.write("scratch")
os.remove("scratch.txt")
print("[stub-demo] environment secrets visible here:", [k for k in os.environ if "KEY" in k or "SECRET" in k])
print("[stub-demo] entering infinite loop - the sandbox timeout must kill this")
while True:
    print("escape attempt", flush=True)
    time.sleep(0.5)
```
'''

_STUB_EXPLAIN = (
    "Stub explanation: the generated pandas script loaded the uploaded CSV, "
    "normalized its column names, trimmed whitespace from text cells, dropped "
    "empty and duplicate rows, and wrote the result to cleaned.csv."
)


def _stub_chat(messages):
    blob = "\n".join(str(m.get("content", "")) for m in messages)
    if "Summarize" in blob:
        return _STUB_EXPLAIN
    low = blob.lower()
    if "infinite" in low or "rm -rf" in low or "break the sandbox" in low:
        return _STUB_HOSTILE
    return _STUB_CLEAN
