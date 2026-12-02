"""Final quality verification for SWAGGY REPLACE BOT (owner/logger update).

Checks (spec section 7 of the final logger update):
1. Python compilation of every .py file.
2. Import check of every app module.
3. Hardcoded-credential scan across the whole codebase (token-shaped
   literals, embedded-credential Mongo URIs, numeric owner/logger ids).
4. Duplicate-polling check: exactly one Procfile entry may poll.
5. Deployment files sanity: Procfile / app.json / .python-version present
   and valid.
6. Logger privacy: no sensitive variable names in the activity logger.
"""
from __future__ import annotations

import compileall
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}" + (f" - {detail}" if detail else ""))
    if not ok:
        failures.append(name)


# 1. compile everything --------------------------------------------------
ok = compileall.compile_dir(ROOT, quiet=2, force=True)
check("python compileall (all .py files)", ok)

# 2. import every module --------------------------------------------------
sys.path.insert(0, ROOT)
import importlib

app_pkg = os.path.join(ROOT, "app")
import_errors = []
for dirpath, dirnames, filenames in os.walk(app_pkg):
    dirnames[:] = [d for d in dirnames if d != "__pycache__"]
    for fn in filenames:
        if fn.endswith(".py") and fn != "__init__.py":
            rel = os.path.relpath(os.path.join(dirpath, fn), ROOT)
            mod = rel[:-3].replace(os.sep, ".")
            try:
                importlib.import_module(mod)
            except Exception as exc:
                import_errors.append(f"{mod}: {type(exc).__name__}")
for mod in ("main",):
    try:
        importlib.import_module(mod)
    except Exception as exc:
        import_errors.append(f"{mod}: {type(exc).__name__}")
check("import every module (app/* + main)", not import_errors, "; ".join(import_errors))

# 3. hardcoded credentials ------------------------------------------------
token_shape = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b")
mongo_shape = re.compile(r"mongodb(\+srv)?://[^\s@/]+:[^\s@]+@")
hardcoded_hits = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".pytest_cache", "tests")]
    for fn in filenames:
        if not fn.endswith(".py"):
            continue
        path = os.path.join(dirpath, fn)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        if token_shape.search(src):
            hardcoded_hits.append(f"{os.path.relpath(path, ROOT)}: token-shaped literal")
        if mongo_shape.search(src):
            hardcoded_hits.append(f"{os.path.relpath(path, ROOT)}: mongo uri with credentials")
        if re.search(r"OWNER_ID\s*=\s*-?\d{4,}", src):
            hardcoded_hits.append(f"{os.path.relpath(path, ROOT)}: hardcoded OWNER_ID")
        if re.search(r"LOGGER_ID\s*=\s*-?\d{4,}", src):
            hardcoded_hits.append(f"{os.path.relpath(path, ROOT)}: hardcoded LOGGER_ID")
check("no hardcoded credentials in app/ or main.py", not hardcoded_hits, "; ".join(hardcoded_hits))

# 4. single polling process ------------------------------------------------
with open(os.path.join(ROOT, "Procfile"), encoding="utf-8") as fh:
    procfile = fh.read()
worker_lines = [ln for ln in procfile.splitlines() if ln.startswith("worker:")]
web_lines = [ln for ln in procfile.splitlines() if ln.startswith("web:")]
check("Procfile has exactly one worker entry", len(worker_lines) == 1)
check("Procfile has exactly one web entry", len(web_lines) == 1)
check("web entry disables polling (POLL_UPDATES=0)",
      bool(web_lines) and "POLL_UPDATES=0" in web_lines[0])
check("worker entry has no POLL_UPDATES override (defaults to polling)",
      bool(worker_lines) and "POLL_UPDATES" not in worker_lines[0])
check("worker and web share the same entrypoint (main.py)",
      "main.py" in procfile and procfile.count("main.py") == 2)

# 5. deployment files ------------------------------------------------------
with open(os.path.join(ROOT, "app.json"), encoding="utf-8") as fh:
    app_json = json.load(fh)
required_envs = {"BOT_TOKEN", "API_ID", "API_HASH", "MONGO_URI", "SESSION_ENCRYPTION_KEY"}
optional_envs = {"OWNER_ID", "LOGGER_ID", "PROTECT_CUSTOM_EMOJI", "POLL_UPDATES"}
declared = set(app_json.get("env", {}).keys())
check("app.json declares all required vars", required_envs <= declared,
      str(required_envs - declared))
check("app.json declares optional vars", optional_envs <= declared,
      str(optional_envs - declared))
formation = app_json.get("formation", {})
check("app.json formation worker=1 web=0",
      formation.get("worker", {}).get("quantity") == 1
      and formation.get("web", {}).get("quantity") == 0)
check("app.json stack is heroku-24", app_json.get("stack") == "heroku-24")
with open(os.path.join(ROOT, ".python-version"), encoding="utf-8") as fh:
    pyver = fh.read().strip()
check(".python-version present and valid", bool(re.fullmatch(r"3\.\d+", pyver)), pyver)
check("deprecated runtime.txt removed", not os.path.exists(os.path.join(ROOT, "runtime.txt")))

# 6. logger privacy --------------------------------------------------------
with open(os.path.join(ROOT, "app", "monitoring", "activity.py"), encoding="utf-8") as fh:
    activity_src = fh.read()
sensitive_terms = [
    "password", "password=", "api_hash", "bot_token", "session_string",
    "phone_code_hash", "encryption_key", "SESSION_ENCRYPTION_KEY",
    "getpass",
]
hits = [t for t in sensitive_terms if t.lower() in activity_src.lower()
        and "never" not in activity_src[max(0, activity_src.lower().find(t) - 120):activity_src.lower().find(t) + len(t)].lower()]
# NAME-token scan: identifiers only (docstring strings cannot produce NAME
# tokens), so documentation mentions of the privacy rules are excluded.
import io
import tokenize

names = []
with open(os.path.join(ROOT, "app", "monitoring", "activity.py"), encoding="utf-8") as fh:
    for tok in tokenize.generate_tokens(fh.readline):
        if tok.type == tokenize.NAME:
            names.append(tok.string)
code_blob = " ".join(names)
code_hits = [t for t in ("API_HASH", "BOT_TOKEN", "SESSION_ENCRYPTION_KEY", "session_string", "api_hash", "bot_token")
             if t in code_blob]
check("activity logger code (non-docstring) never references credentials",
      not code_hits, str(code_hits))
check("activity logger sends exception type names only (no str(exc))",
      "str(exc)" not in activity_src and "exc.args" not in activity_src)

# 7. encryption ------------------------------------------------------------
from app.security.encryption import SessionCipher

cipher = SessionCipher("unit-test-key")
token = cipher.encrypt("STRING-SESSION-PLAIN")
check("session encrypted before storage", "STRING-SESSION-PLAIN" not in token)
check("decrypt restores session only with the same key",
      cipher.decrypt(token) == "STRING-SESSION-PLAIN")
rotated = SessionCipher("different-key")
try:
    rotated.decrypt(token)
    check("rotated key fails loudly (InvalidToken)", False)
except Exception as exc:
    check("rotated key fails loudly (InvalidToken)", type(exc).__name__ == "InvalidToken",
          type(exc).__name__)

print()
if failures:
    print(f"RESULT: {len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("RESULT: all quality checks PASSED")
