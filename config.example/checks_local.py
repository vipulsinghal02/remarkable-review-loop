"""Optional extra upload checks. Copy to ~/.config/rmk/checks_local.py and adapt.

Each function returns a list of findings:
  {"level": "block" | "block_token" | "warn", "msg": str, "token": str (block_token only)}
"block" has no override; "block_token" can be allowed per token with `rmk check --allow-token`.
"""
import re

EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
API_KEY = re.compile(r"\b(?:sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{16,}\b")


def check_text(text, src):
    out = [{"level": "block", "msg": f"API-key-like string in {src}: {m[:12]}..."} for m in API_KEY.findall(text)]
    out += [{"level": "block_token", "token": m, "msg": f"e-mail address in {src}: {m}"}
            for m in sorted(set(EMAIL.findall(text)))]
    return out


def check_tex(path, source):
    return []
