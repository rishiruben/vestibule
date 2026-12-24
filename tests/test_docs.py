"""The docs describe what's there: every tool an agent has, every picture and every linked file."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md")), ROOT / "docs/index.html"]


def test_every_tool_is_described():
    tools = set(re.findall(r"^    (?:async )?def (\w+)\(.*?(?:\) -> |$)", (ROOT / "vestibule/mcp_server.py").read_text().split("def read(title")[1], re.M)) - {"fn"}
    assert {"who_is_home", "ask_home", "request_access", "see_room"} <= tools
    for page in ("README.md", "docs/AGENTS.md"):
        assert not {t for t in tools if f"`{t}" not in (ROOT / page).read_text()}, page


def test_every_picture_and_linked_file_exists():
    missing = []
    for page in PAGES:
        text = page.read_text()
        links = re.findall(r"""(?:src|srcset|href)="([^"#]+)"|\]\(([^)#\s]+)""", text) + [(u, "") for u in re.findall(r"url\(([^)\"]+)\)", text)]
        for link in (a or b for a, b in links):
            if link.startswith("https://github.com/rishiruben/vestibule/blob/main/"):
                target = ROOT / link.split("/blob/main/")[1]
            elif re.match(r"[a-z]+:", link):
                continue
            else:
                target = page.parent / link
            if not target.exists():
                missing.append(f"{page.name}: {link}")
    assert not missing
