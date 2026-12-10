"""Coding Department: Generates complete, runnable, ready-to-sell product codebases (.zip) from MVP Specs."""

from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from datetime import datetime, timezone
from typing import Any, Optional

from bson import ObjectId
from pydantic import BaseModel, Field

from database import db_manager, serialize_doc
import uuid
from events import log_agent_event, send_team_message, set_agent_state, ws_manager
from models import AgentStatus
from notifier import send_telegram_alert
from llm_brain import GEMINI_MODEL, llm_brain

logger = logging.getLogger("virtual_ai_office.agents.coding_department")

try:
    from google.genai import types
except ImportError:
    types = None


class GeneratedFile(BaseModel):
    path: str = Field(description="Relative file path inside the product folder, e.g. manifest.json or main.py")
    content: str = Field(description="Complete, runnable source code with zero placeholders or TODOs")


class BuiltProductBundle(BaseModel):
    folder_name: str
    product_type: str = Field(description="chrome_extension | fastapi_micro_api | automation_script")
    files: list[GeneratedFile]
    install_guide: str
    gumroad_pitch: str


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:40] or "vedaverse-product"


def _id_q(item_id: str) -> dict[str, Any]:
    return {"_id": ObjectId(item_id)} if ObjectId.is_valid(item_id) else {"_id": item_id}


def _fallback_chrome_extension(spec: dict[str, Any]) -> dict[str, Any]:
    name = spec.get("product_name", "VedaVerse Micro-Tool")
    slug = _slugify(name)
    desc = spec.get("tagline", "One-click productivity micro-tool.")[:120]

    manifest = json.dumps(
        {
            "manifest_version": 3,
            "name": name,
            "version": "1.0.0",
            "description": desc,
            "permissions": ["activeTab", "scripting", "storage"],
            "action": {"default_popup": "popup.html", "default_title": name},
        },
        indent=2,
    )

    popup_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>{name}</title>
  <style>
    body {{ font-family: system-ui, sans-serif; width: 320px; margin: 0; padding: 14px; background: #0f172a; color: #f8fafc; }}
    h1 {{ font-size: 15px; margin: 0 0 6px; color: #fbbf24; }}
    p {{ font-size: 12px; color: #cbd5e1; margin: 0 0 12px; line-height: 1.4; }}
    button {{ width: 100%; padding: 10px; border: 0; border-radius: 8px; background: #10b981; color: #fff; font-weight: 600; cursor: pointer; }}
    button:hover {{ background: #059669; }}
    #status {{ margin-top: 10px; font-size: 11px; color: #94a3b8; white-space: pre-wrap; }}
  </style>
</head>
<body>
  <h1>{name}</h1>
  <p>{desc}</p>
  <button id="runBtn">Extract & Export CSV</button>
  <div id="status">Ready on current tab.</div>
  <script src="popup.js"></script>
</body>
</html>
"""

    popup_js = """document.getElementById('runBtn').addEventListener('click', async () => {
  const status = document.getElementById('status');
  status.textContent = 'Scanning active page...';
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id) {
    status.textContent = 'No active tab found.';
    return;
  }
  const [{ result }] = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    func: () => {
      const items = [];
      const seen = new Set();
      document.querySelectorAll('a[href], article, [data-urn]').forEach((el) => {
        const text = (el.innerText || '').trim().replace(/\\s+/g, ' ');
        const href = el.href || el.querySelector('a[href]')?.href || '';
        if (text.length > 24 && !seen.has(text.slice(0, 60))) {
          seen.add(text.slice(0, 60));
          items.push({ text: text.slice(0, 220), url: href });
        }
      });
      return items.slice(0, 200);
    },
  });

  if (!result || result.length === 0) {
    status.textContent = 'No items detected on this page. Scroll to load content and retry.';
    return;
  }

  const esc = (v) => '"' + String(v || '').replace(/"/g, '""') + '"';
  const csv = ['Title / Snippet,URL', ...result.map((r) => `${esc(r.text)},${esc(r.url)}`)].join('\\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'exported-items.csv';
  a.click();
  URL.revokeObjectURL(url);
  status.textContent = `Exported ${result.length} items to exported-items.csv!`;
});
"""

    return {
        "folder_name": slug,
        "product_type": "chrome_extension",
        "files": [
            {"path": "manifest.json", "content": manifest},
            {"path": "popup.html", "content": popup_html},
            {"path": "popup.js", "content": popup_js},
        ],
        "install_guide": (
            f"# How to Install {name}\n\n"
            "1. Unzip this folder on your computer.\n"
            "2. Open Chrome and go to `chrome://extensions/`.\n"
            "3. Enable **Developer mode** (top right).\n"
            "4. Click **Load unpacked** and select this unzipped folder.\n"
            "5. Pin the extension and click **Extract & Export CSV** on any page!\n"
        ),
        "gumroad_pitch": f"{spec.get('seo_listing_title', name)}\n\n{spec.get('seo_listing_description', desc)}\n\nPrice: {spec.get('pricing_model', '₹399')}",
    }


def _fallback_fastapi_service(spec: dict[str, Any]) -> dict[str, Any]:
    name = spec.get("product_name", "VedaVerse Micro-API")
    slug = _slugify(name)
    desc = spec.get("tagline", "Stateless FastAPI micro-service for RapidAPI.")

    main_py = f'''"""{name} — Production FastAPI Micro-API for RapidAPI / Render."""

from fastapi import FastAPI
from pydantic import BaseModel
import re

app = FastAPI(title="{name}", version="1.0.0")


class ExtractRequest(BaseModel):
    text: str


@app.get("/health")
def health():
    return {{"status": "ok", "service": "{slug}"}}


@app.post("/v1/process")
def process_payload(req: ExtractRequest):
    raw = req.text.strip()
    amounts = re.findall(r"(?:₹|Rs\\.?|\\$|INR)\\s?[0-9,]+(?:\\.[0-9]{{1,2}})?", raw, flags=re.I)
    emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{{2,}}", raw)
    return {{
        "status": "ok",
        "char_count": len(raw),
        "detected_amounts": amounts,
        "detected_emails": emails,
        "preview": raw[:240],
    }}
'''
    reqs = "fastapi>=0.115.0\nuvicorn[standard]>=0.30.0\npydantic>=2.9.0\n"
    return {
        "folder_name": slug,
        "product_type": "fastapi_micro_api",
        "files": [
            {"path": "main.py", "content": main_py},
            {"path": "requirements.txt", "content": reqs},
        ],
        "install_guide": (
            f"# Deploy {name}\n\n"
            "1. Run locally: `pip install -r requirements.txt && uvicorn main:app --reload`\n"
            "2. Deploy on Render Free (`uvicorn main:app --host 0.0.0.0 --port $PORT`).\n"
            "3. Connect your Render URL to RapidAPI and set ₹399/mo Pro tier.\n"
        ),
        "gumroad_pitch": f"{spec.get('seo_listing_title', name)}\n\n{spec.get('seo_listing_description', desc)}",
    }


PLACEHOLDER_RE = re.compile(r"\bTODO\b|\bFIXME\b|YOUR_API_KEY|lorem ipsum|<your[-_ ]", re.IGNORECASE)
LOCAL_REF_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"'#?]+)["']""", re.IGNORECASE)


def validate_bundle(bundle: dict[str, Any]) -> dict[str, Any]:
    """Static checks that catch code which would not even load/run. Errors = must fix; warnings = review."""
    files = {str(f.get("path", "")).lstrip("./\\"): str(f.get("content", "")) for f in bundle.get("files", [])}
    errors: list[str] = []
    warnings: list[str] = []

    if not files:
        errors.append("No files generated")
    for path, content in files.items():
        if not content.strip():
            errors.append(f"{path}: file is empty")
            continue
        if path.endswith(".json"):
            try:
                json.loads(content)
            except json.JSONDecodeError as exc:
                errors.append(f"{path}: invalid JSON ({exc.msg} at line {exc.lineno})")
        elif path.endswith(".py"):
            try:
                compile(content, path, "exec")
            except SyntaxError as exc:
                errors.append(f"{path}: Python syntax error line {exc.lineno}: {exc.msg}")
        if path.endswith((".html", ".htm")):
            base = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
            for ref in LOCAL_REF_RE.findall(content):
                if ref.startswith(("http:", "https:", "//", "data:", "mailto:", "chrome:")):
                    continue
                if (base + ref.lstrip("./")) not in files and ref.lstrip("./") not in files:
                    errors.append(f"{path}: references missing file '{ref}'")
        if PLACEHOLDER_RE.search(content):
            warnings.append(f"{path}: contains a placeholder (TODO / YOUR_API_KEY / lorem ipsum)")

    if bundle.get("product_type") == "chrome_extension" or "manifest.json" in files:
        try:
            manifest = json.loads(files.get("manifest.json", ""))
        except json.JSONDecodeError:
            manifest = None
        if manifest is None:
            errors.append("Chrome extension has no valid manifest.json")
        else:
            if manifest.get("manifest_version") != 3:
                errors.append("manifest.json: manifest_version must be 3")
            refs: list[str] = []
            refs.append((manifest.get("action") or {}).get("default_popup") or "")
            refs.append((manifest.get("background") or {}).get("service_worker") or "")
            for cs in manifest.get("content_scripts") or []:
                refs.extend(cs.get("js") or [])
                refs.extend(cs.get("css") or [])
            icons = manifest.get("icons") or {}
            refs.extend(icons.values() if isinstance(icons, dict) else [])
            for ref in filter(None, refs):
                if str(ref).lstrip("./") not in files:
                    errors.append(f"manifest.json: references missing file '{ref}'")

    return {"ok": not errors, "errors": errors[:12], "warnings": warnings[:12], "files_checked": len(files)}


def _gemini_bundle(client: Any, prompt: str) -> Optional[dict[str, Any]]:
    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=BuiltProductBundle,
                temperature=0.3,
            ),
        )
        return json.loads(resp.text)
    except Exception as exc:
        logger.warning("Gemini Coding Department build failed: %s", exc)
        return None


async def build_product_from_spec(spec_id: str) -> Optional[dict[str, Any]]:
    assert db_manager.db is not None
    spec = serialize_doc(await db_manager.db.product_specs.find_one(_id_q(spec_id)))
    if not spec:
        return None

    marketplace = spec.get("marketplace", "Chrome Web Store")
    client = llm_brain._get_client()
    bundle: Optional[dict[str, Any]] = None
    generated_by = "template"
    validation: dict[str, Any] = {}
    attempts = 0

    if client is not None and types is not None:
        prompt = f"""You are the Lead Engineer in VedaVerse Coding Department.
Build a complete, working, ready-to-sell MVP starter codebase for this product spec:
Product Name: {spec.get('product_name')}
Marketplace: {marketplace}
Tagline: {spec.get('tagline')}
MVP Features: {spec.get('mvp_features')}
Tech Stack: {spec.get('tech_stack')}

Rules:
- If marketplace is Chrome Web Store, generate a working Manifest V3 Chrome extension (manifest.json, popup.html, popup.js).
- If marketplace is RapidAPI, generate a working stateless FastAPI service (main.py, requirements.txt).
- Otherwise generate a clean standalone web/HTML+JS tool or Python automation script (index.html + app.js or script.py + README.md).
- ZERO TODOs or placeholders — every file must run out of the box.
- Every file referenced from manifest.json or HTML (popup, scripts, icons, css) MUST be included in files.
  Do not reference icon PNGs (you cannot generate binary files) — omit "icons" from the manifest.
"""
        # Generate, check, and give Gemini one chance to fix its own errors
        for attempt in range(2):
            attempts = attempt + 1
            candidate = _gemini_bundle(client, prompt)
            if not candidate or not candidate.get("files"):
                continue
            validation = validate_bundle(candidate)
            bundle, generated_by = candidate, "gemini"
            if validation["ok"]:
                break
            prompt += (
                "\n\nYour previous attempt FAILED these automated checks — return the full corrected bundle:\n- "
                + "\n- ".join(validation["errors"])
            )

    if not bundle or not bundle.get("files"):
        bundle = _fallback_fastapi_service(spec) if marketplace == "RapidAPI" else _fallback_chrome_extension(spec)
        generated_by = "template"
        validation = validate_bundle(bundle)

    # Only AI-built code that passed every check, for this specific problem, is worth selling
    # Static parsing does not prove functionality or customer acceptance.
    sellable = False

    doc = {
        "spec_id": spec["id"],
        "product_name": spec.get("product_name", "VedaVerse Product"),
        "marketplace": marketplace,
        "folder_name": _slugify(bundle.get("folder_name", spec.get("product_name", "product"))),
        "product_type": bundle.get("product_type", "chrome_extension"),
        "files": bundle.get("files", []),
        "install_guide": bundle.get("install_guide", ""),
        "gumroad_pitch": bundle.get("gumroad_pitch", ""),
        "seo_listing_title": spec.get("seo_listing_title", ""),
        "seo_listing_description": spec.get("seo_listing_description", ""),
        "generated_by": generated_by,
        "validation": validation,
        "build_attempts": attempts,
        "sellable": sellable,
        "review_required": True,
        "static_checks_passed": bool(validation.get("ok", False)),
        "created_at": datetime.now(timezone.utc),
    }

    existing = await db_manager.db.coding_builds.find_one({"spec_id": spec["id"]})
    if existing:
        await db_manager.db.coding_builds.update_one({"spec_id": spec["id"]}, {"$set": doc})
        saved = serialize_doc(await db_manager.db.coding_builds.find_one({"spec_id": spec["id"]}))
    else:
        res = await db_manager.db.coding_builds.insert_one(doc)
        doc["_id"] = res.inserted_id
        saved = serialize_doc(doc)

    assert saved is not None
    await ws_manager.broadcast("coding_build_ready", saved)
    errors = validation.get("errors", [])
    if sellable:
        team_msg = f"Coding Department built '{saved['product_name']}' ({len(saved['files'])} files, AI-written, all checks passed) — ready to test & list."
        log_msg = f"[Coding Dept] {saved['product_name']}: passed all checks"
    else:
        reason = "generic template, does not solve this problem" if generated_by == "template" else (f"{len(errors)} check errors" if errors else "human functional review required")
        team_msg = f"Coding Department built '{saved['product_name']}' but it is NOT ready to sell ({reason}) — needs a human fix."
        log_msg = f"[Coding Dept] {saved['product_name']}: NOT sellable ({reason}) {'; '.join(errors[:2])}"
    await send_team_message("product_spec_agent", "manager_agent", "code_built", team_msg)
    await log_agent_event("product_spec_agent", log_msg, level="success" if sellable else "warning")
    return saved


def create_zip_bytes(build_doc: dict[str, Any]) -> tuple[bytes, str]:
    folder = build_doc.get("folder_name") or "vedaverse-product"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in build_doc.get("files", []):
            rel = str(f.get("path", "file.txt")).lstrip("/\\")
            zf.writestr(f"{folder}/{rel}", str(f.get("content", "")))
        if build_doc.get("install_guide"):
            zf.writestr(f"{folder}/INSTALL_GUIDE.md", str(build_doc["install_guide"]))
        if build_doc.get("gumroad_pitch"):
            zf.writestr(f"{folder}/STORE_LISTING.md", str(build_doc["gumroad_pitch"]))
    buf.seek(0)
    return buf.read(), f"{folder}.zip"


async def run_requirement_to_code_pipeline(requirement: str, marketplace_hint: str = "auto") -> dict[str, Any]:
    """Full end-to-end flow: Requirement -> Atlas ROI -> Nova MVP Spec -> Coding Lab .zip."""
    assert db_manager.db is not None
    req_text = requirement.strip()

    # 1. Atlas evaluates the requirement
    await set_agent_state("manager_agent", AgentStatus.SCANNING, f"Evaluating requirement: {req_text[:36]}...")
    await send_team_message("founder", "manager_agent", "requirement", req_text)
    eval_res = await llm_brain.evaluate_pain_point(req_text, req_text, "founder:requirement")

    mkt = marketplace_hint if marketplace_hint != "auto" else eval_res.get("marketplace", "Chrome Web Store")
    opp_doc = {
        "title": eval_res.get("title") or req_text[:72],
        "pain_point": eval_res.get("pain_point") or req_text,
        "source": "founder:requirement",
        "source_url": f"vedaverse://req/{uuid.uuid4().hex[:12]}",
        "marketplace": mkt,
        "pricing_tier": eval_res.get("pricing_tier", "₹399/mo"),
        "roi_score": float(eval_res.get("roi_score", 8.8)),
        "support_risk": "low",
        "zero_dependency_reason": eval_res.get("zero_dependency_reason", "Direct founder requirement."),
        "status": "approved",
        "created_at": datetime.now(timezone.utc),
    }
    opp_res = await db_manager.db.opportunities.insert_one(opp_doc)
    opp_doc["_id"] = opp_res.inserted_id
    opp = serialize_doc(opp_doc)
    assert opp is not None
    await ws_manager.broadcast("opportunity_created", opp)
    await set_agent_state("manager_agent", AgentStatus.IDLE, "Requirement approved -> handed to Nova & Coding Lab")

    # 2. Nova generates Weekend MVP Spec
    from agents.product_spec_agent import generate_spec_for_opportunity

    spec = await generate_spec_for_opportunity(opp["id"])
    if not spec:
        raise RuntimeError("Failed to generate spec for requirement")

    # 3. Coding Lab builds the runnable .zip codebase
    build = await build_product_from_spec(spec["id"])
    assert build is not None

    await send_telegram_alert(
        f"<b>Coding Lab Built Product!</b>\n"
        f"Product: {build['product_name']}\n"
        f"Type: {build['product_type']} ({len(build['files'])} files)\n"
        f"Download .zip for functional review; not approved for sale."
    )
    return {"opportunity": opp, "spec": spec, "build": build}
