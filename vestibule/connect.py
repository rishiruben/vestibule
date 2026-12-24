"""One-command agent connection: the resident never sees, copies or pastes a token.

Flow:
1. In the app, under Agents, the resident chooses "Add an agent", Hermes, and what it may see. Vestibule
   creates the grant and a one-time code (single use, 10 minutes), stored in the shared database.
2. The app shows one command to paste on the computer Hermes runs on, e.g.
     curl -fsS http://192.168.1.20:8765/connect/K7Q2M9XD | sh
3. On the agent's machine, that fetches a small script from the Vestibule agent server. Fetching it
   uses up the code, and the script carries the token. It backs up Hermes's config, adds (or
   replaces) the `vestibule` MCP entry, checks that the file still parses, locks it down, and runs
   `hermes mcp test vestibule`.
"""
from __future__ import annotations

import hashlib
import secrets
import shlex
from datetime import datetime, timedelta, timezone
from typing import Optional

from .memory import Memory, utc_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS connect_codes (
  code_hash TEXT PRIMARY KEY, agent TEXT NOT NULL, token TEXT NOT NULL, mcp_url TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
"""
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def _h(code: str) -> str:
    return hashlib.sha256(code.strip().upper().replace("-", "").encode()).hexdigest()


class ConnectCodes:
    def __init__(self, memory: Memory):
        self.db = memory.db
        self.db.executescript(SCHEMA)

    def issue(self, agent: str, token: str, mcp_url: str, ttl_minutes: int = 10,
              now: Optional[datetime] = None) -> str:
        now = now or datetime.now(timezone.utc)
        self.db.execute("DELETE FROM connect_codes WHERE expires_at < ?", (utc_iso(now),))
        code = "".join(secrets.choice(ALPHABET) for _ in range(10))
        self.db.execute("INSERT INTO connect_codes(code_hash, agent, token, mcp_url, expires_at) VALUES (?,?,?,?,?)",
                        (_h(code), agent, token, mcp_url, utc_iso(now + timedelta(minutes=ttl_minutes))))
        self.db.commit()
        return code

    def redeem(self, code: str, now: Optional[datetime] = None) -> Optional[dict]:
        """Use up a code: returns {agent, token, mcp_url} once, then never again."""
        now = now or datetime.now(timezone.utc)
        r = self.db.execute("SELECT * FROM connect_codes WHERE code_hash=?", (_h(code),)).fetchone()
        self.db.execute("DELETE FROM connect_codes WHERE code_hash=? OR expires_at < ?", (_h(code), utc_iso(now)))
        self.db.commit()
        if r is None or r["expires_at"] < utc_iso(now):
            return None
        return {"agent": r["agent"], "token": r["token"], "mcp_url": r["mcp_url"]}


def hermes_script(mcp_url: str, token: str, server_name: str = "vestibule") -> str:
    """POSIX sh that adds Vestibule to Hermes's ~/.hermes/config.yaml safely and tests it."""
    q = shlex.quote
    return f"""#!/bin/sh
# Vestibule -> Hermes connector. Generated once; the link that served it no longer works.
set -eu
CFG="${{HERMES_HOME:-$HOME/.hermes}}/config.yaml"
NAME={q(server_name)}
URL={q(mcp_url)}
TOKEN={q(token)}
mkdir -p "$(dirname "$CFG")"
[ -f "$CFG" ] || : > "$CFG"
BAK="$CFG.bak-vestibule-$(date +%Y%m%d%H%M%S)"
cp "$CFG" "$BAK"
TMP="$CFG.tmp-vestibule"

# A one-off `ssh host "cmd"` doesn't load the login shell's PATH, so look where Hermes usually lives,
# then ask the login shell itself.
for d in "$HOME/.local/bin" "$HOME/bin" "$HOME/.hermes/bin" "$HOME/.hermes/venv/bin" "$HOME/.cargo/bin" /usr/local/bin /opt/homebrew/bin; do
  [ -d "$d" ] && PATH="$PATH:$d"
done
if ! command -v hermes >/dev/null 2>&1 && [ -n "${{SHELL:-}}" ]; then
  HP="$("$SHELL" -lc 'command -v hermes' 2>/dev/null || true)"
  [ -n "$HP" ] && PATH="$PATH:$(dirname "$HP")"
fi
export PATH

# Find a Python that can read YAML (Hermes's own environment first) to merge without breaking the file.
PY=""
if command -v hermes >/dev/null 2>&1; then
  HB="$(command -v hermes)"; SHEBANG="$(head -n 1 "$HB" 2>/dev/null | sed -n 's/^#!//p' | awk '{{print $1}}')"
  [ -n "$SHEBANG" ] && [ -x "$SHEBANG" ] && "$SHEBANG" -c 'import yaml' 2>/dev/null && PY="$SHEBANG"
fi
[ -z "$PY" ] && command -v python3 >/dev/null 2>&1 && python3 -c 'import yaml' 2>/dev/null && PY=python3

if [ -n "$PY" ]; then
  NAME="$NAME" URL="$URL" TOKEN="$TOKEN" CFG="$CFG" TMP="$TMP" "$PY" - <<'PYEOF'
import os, sys, yaml
cfg, tmp = os.environ["CFG"], os.environ["TMP"]
entry = {{"url": os.environ["URL"], "headers": {{"Authorization": "Bearer " + os.environ["TOKEN"]}}}}
try:  # ruamel.yaml keeps the file's comments and layout
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    with open(cfg) as f:
        data = y.load(f) or {{}}
    if "mcp_servers" not in data or not data["mcp_servers"]:
        data["mcp_servers"] = {{}}
    data["mcp_servers"][os.environ["NAME"]] = entry
    with open(tmp, "w") as f:
        y.dump(data, f)
    how = "kept comments"
except ImportError:
    with open(cfg) as f:
        data = yaml.safe_load(f) or {{}}
    if not isinstance(data, dict):
        raise SystemExit("Hermes config isn't a YAML mapping; left untouched")
    servers = data.get("mcp_servers") or {{}}
    servers[os.environ["NAME"]] = entry
    data["mcp_servers"] = servers
    with open(tmp, "w") as f:
        yaml.safe_dump(data, f, sort_keys=False, default_flow_style=False)
    how = "comments are in the backup"
yaml.safe_load(open(tmp))  # must still parse
print("(merged with " + sys.executable.rsplit("/", 1)[-1] + "; " + how + ")")
PYEOF
else
  # No YAML library: line-based edit for the common 2-space layout.
  awk -v name="$NAME" -v url="$URL" -v tok="$TOKEN" '
    function block() {{ printf "  %s:\\n    url: \\"%s\\"\\n    headers:\\n      Authorization: \\"Bearer %s\\"\\n", name, url, tok }}
    /^mcp_servers:[ \\t]*(\\{{\\}}[ \\t]*)?(#.*)?$/ {{ print "mcp_servers:"; block(); inmcp=1; added=1; next }}
    inmcp && $0 ~ "^  " name ":" {{ skip=1; next }}
    skip {{ if ($0 ~ /^    / || $0 ~ /^[ \\t]*$/) next; skip=0 }}
    inmcp && /^[^ \\t#]/ {{ inmcp=0 }}
    {{ print }}
    END {{ if (!added) {{ print ""; print "mcp_servers:"; block() }} }}
  ' "$CFG" > "$TMP"
fi

mv "$TMP" "$CFG"
chmod 600 "$CFG"
echo "Vestibule added to Hermes: $CFG (backup: $BAK)"
if command -v hermes >/dev/null 2>&1; then
  if hermes mcp test "$NAME"; then
    echo "Connected. In Hermes, run /reload-mcp or start a new session, then ask: is anyone in the living room?"
  else
    echo "Hermes couldn't connect yet. Is the Vestibule agent server running on the Mac, and is port 8765 allowed?"
    exit 1
  fi
else
  echo "Hermes CLI not found on PATH here; start a new Hermes session to load Vestibule."
fi
"""
