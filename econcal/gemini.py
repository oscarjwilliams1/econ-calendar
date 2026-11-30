"""Minimal Gemini client: plain generateContent with JSON output (free tier, no search tool)."""
import base64
import json
import os
import time

import requests

URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"


class GeminiError(Exception):
    pass


def _models():
    first = os.environ.get("GEMINI_MODEL") or "gemini-flash-lite-latest"
    out = [first]
    for m in ("gemini-flash-lite-latest", "gemini-flash-latest"):
        if m not in out:
            out.append(m)
    return out


def ask_json(prompt, pdf_bytes=None, temperature=0.2, max_tokens=4096):
    """Send a prompt (optionally with a PDF) and return parsed JSON. Raises GeminiError."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise GeminiError("GEMINI_API_KEY is not set")
    parts = []
    if pdf_bytes is not None:
        parts.append({"inline_data": {"mime_type": "application/pdf",
                                      "data": base64.b64encode(pdf_bytes).decode("ascii")}})
    parts.append({"text": prompt})
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens,
                                 "responseMimeType": "application/json"}}
    last = None
    for model in _models():
        for attempt in range(3):
            try:
                r = requests.post(URL % model, headers={"x-goog-api-key": key}, json=body, timeout=120)
            except requests.RequestException as e:
                last = "%s: %s" % (model, e)
                time.sleep(4 * (attempt + 1))
                continue
            if r.status_code in (429, 500, 503):
                last = "%s: HTTP %s %s" % (model, r.status_code, r.text[:200])
                time.sleep(6 * (attempt + 1))
                continue
            if r.status_code != 200:
                last = "%s: HTTP %s %s" % (model, r.status_code, r.text[:300])
                break  # try next model
            try:
                cand = r.json()["candidates"][0]
                text = "".join(p.get("text", "") for p in cand["content"]["parts"])
                return json.loads(text)
            except (KeyError, IndexError, ValueError) as e:
                last = "%s: unparseable response (%s)" % (model, e)
                break
    raise GeminiError(last or "no model answered")
