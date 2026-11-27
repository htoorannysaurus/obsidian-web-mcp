import os
from pathlib import Path

# Vault configuration
VAULT_PATH = Path(
    os.environ.get("VAULT_PATH", os.path.expanduser("~/Obsidian/MyVault"))
)
VAULT_MCP_TOKEN = os.environ.get("VAULT_MCP_TOKEN", "")
VAULT_MCP_PORT = int(os.environ.get("VAULT_MCP_PORT", "8420"))
# Extra Host header patterns to accept besides localhost and the public domain,
# e.g. a Tailscale serve name: ALLOWED_HOSTS_EXTRA="myhost.tailnet.ts.net:*"
ALLOWED_HOSTS_EXTRA = [
    host.strip()
    for host in os.environ.get("ALLOWED_HOSTS_EXTRA", "").split(",")
    if host.strip()
]
VAULT_BOOTSTRAP_FILE = os.environ.get("VAULT_BOOTSTRAP_FILE", "").strip()
# Vault-relative folder holding the chronological daily journal. Surfaced in the
# connector's suggested first calls, so it must match the deployment's layout.
VAULT_DAILY_LOG_PREFIX = os.environ.get(
    "VAULT_DAILY_LOG_PREFIX", "daily-logs"
).strip().strip("/")

# OAuth 2.0 client credentials (for Claude app integration)
VAULT_OAUTH_CLIENT_ID = os.environ.get("VAULT_OAUTH_CLIENT_ID", "vault-mcp-client")
VAULT_OAUTH_CLIENT_SECRET = os.environ.get("VAULT_OAUTH_CLIENT_SECRET", "")
OAUTH_TOKEN_TTL = int(os.environ.get("OAUTH_TOKEN_TTL", "86400"))
REVOKED_OAUTH_CLIENT_IDS = {
    client_id.strip()
    for client_id in os.environ.get("REVOKED_OAUTH_CLIENT_IDS", "").split(",")
    if client_id.strip()
}

# Safety limits
MAX_CONTENT_SIZE = 1_000_000  # 1MB max write size
MAX_BOOTSTRAP_SIZE = 100_000  # 100KB max agent-orientation guide
MAX_BATCH_SIZE = 20  # Max files per batch operation
MAX_SEARCH_RESULTS = 50  # Max results per search
DEFAULT_SEARCH_RESULTS = 20
MAX_LIST_DEPTH = 5  # Max directory recursion depth
CONTEXT_LINES = 2  # Default lines of context in search results

# Directories to never expose or modify
# Built-in exclusions (always applied) + user-configured extras via EXCLUDED_DIRS_EXTRA env var
# Example: EXCLUDED_DIRS_EXTRA="day-one-archive,transcripts,incoming"
_BUILTIN_EXCLUDED_DIRS = {".obsidian", ".trash", ".git", ".DS_Store"}
_EXTRA_EXCLUDED_DIRS = {
    d.strip() for d in os.environ.get("EXCLUDED_DIRS_EXTRA", "").split(",") if d.strip()
}
EXCLUDED_DIRS = _BUILTIN_EXCLUDED_DIRS | _EXTRA_EXCLUDED_DIRS

# Root-anchored exclusions via EXCLUDED_ROOT_DIRS env var. Unlike EXCLUDED_DIRS,
# which hides a name at every depth, these hide only a top-level folder of the
# vault. Use this when the vault root holds machine directories whose names also
# occur legitimately deeper in the tree (e.g. "scripts", "tasks", "memory").
# Example: EXCLUDED_ROOT_DIRS="tasks,memory,scripts"
EXCLUDED_ROOT_DIRS = {
    d.strip().strip("/")
    for d in os.environ.get("EXCLUDED_ROOT_DIRS", "").split(",")
    if d.strip().strip("/")
}


def is_excluded_parts(parts) -> bool:
    """Return True if a vault-relative path tuple is hidden.

    Applies the dot-prefix rule, the at-any-depth EXCLUDED_DIRS names, and the
    root-anchored EXCLUDED_ROOT_DIRS. Callers that need distinct error messages
    per rule check the individual sets instead.
    """
    parts = tuple(parts)
    if not parts:
        return False
    if any(part.startswith(".") for part in parts):
        return True
    if EXCLUDED_DIRS & set(parts):
        return True
    return parts[0] in EXCLUDED_ROOT_DIRS

# Search demotion via SEARCH_DEMOTE_GLOBS env var: comma-separated globs for bulk
# material (transcripts, newsletters, message archives, chat exports) that stays
# searchable but ranks below every other file. Globs match vault-relative paths
# at any depth; a glob without a leading "**/" gets one, so "x/**" means
# "**/x/**". Example: SEARCH_DEMOTE_GLOBS="**/newsletters/**,**/*-imessage-archive.md"
def _demote_glob(raw: str) -> str:
    glob = raw.strip().lstrip("/")
    return glob if glob.startswith("**/") else f"**/{glob}"


SEARCH_DEMOTE_GLOBS = tuple(
    _demote_glob(g)
    for g in os.environ.get("SEARCH_DEMOTE_GLOBS", "").split(",")
    if g.strip().strip("/")
)


def is_demoted(rel_path: str) -> bool:
    """Return True if a vault-relative path matches SEARCH_DEMOTE_GLOBS."""
    import fnmatch

    # fnmatch's "*" spans "/", so "**/x/**" behaves as "*/x/*"; prefixing "/"
    # lets it match a folder at the vault root too.
    anchored = "/" + rel_path.lstrip("/")
    return any(fnmatch.fnmatchcase(anchored, glob) for glob in SEARCH_DEMOTE_GLOBS)


# Frontmatter index refresh interval (seconds)
FRONTMATTER_INDEX_DEBOUNCE = 5.0

# Rate limiting (tool calls per minute) -- tracked in-memory for this single-user process
RATE_LIMIT_READ = 100
RATE_LIMIT_WRITE = 30
