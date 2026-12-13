"""Crawler-files capability: the documents a site publishes about itself.

`robots.txt`, the XML sitemap and `llms.txt` are the site describing itself to
crawlers. They are also the three documents nobody reads until something has gone
wrong for months: a `Disallow: /` left over from a staging lock looks exactly like
a healthy site, and a sitemap that silently stopped being generated looks exactly
like a site with nothing to index.

**Two sources, one set of rules.** In static mode these are files in the build
output; in live mode they are three URLs. The rules above them cannot tell the
difference, which is the same arrangement `pages` gives the page-reading
capabilities (D33) — here applied to the three documents rather than to the pages.

**Two rules need a build and drop out of a live run**, exactly as
`icon.file_missing` does in `images`: whether a *built page* is missing from the
sitemap, and whether a *sitemap URL* is served, are answers about the build. In
exchange, one rule needs a server and drops out of a static run: a file in a
build cannot refuse anyone. A live run asks for each document as the audit's own
user-agent and as the configured AI crawlers, and reports a 401/402/403 as
`access.blocked` instead of turning it into `*.missing`. It also reads
`Content-Signal` from robots.txt and reports a declaration that contradicts the
site policy (D63). A live run is still worth making — a `Disallow: /` is worth
finding on any site — so unlike `links` this capability does not refuse; it
reports less and says which rules it ran.

**No coverage claim is made from a sitemap that could not be read.** A sitemap
that fails to parse, or that a soft 404 answered with an HTML page, would make
every page on the site look absent from it. That is the loudest wrong answer this
capability could produce, so the coverage rules are skipped whenever the sitemap
was not read, and a separate rule reports the sitemap itself.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

from ... import pages as pages_module
from ... import sitemaps, urls
from ...report import TOOL_NAME, TOOL_VERSION

CRITICAL = "critical"
WARNING = "warning"
REPORT_VERSION = "1"

# Three or four requests, so this is a constant rather than a config entry.
# `redirects` made its timeout configurable because a site can have hundreds of
# rules; here there is nothing to tune.
TIMEOUT_SECONDS = 10

# Paths that are delivery rather than content. Blocking them stops a crawler
# rendering the page, and a page that cannot be rendered cannot be indexed.
ASSET_PREFIXES = (
    "/css", "/js", "/images", "/img", "/media", "/assets", "/fonts",
    "/static", "/uploads",
)

# Rules that answer a question about the build. Absent from a live run's
# `rules_run`, because a rule that cannot run must never read as one that found
# nothing.
STATIC_ONLY = ("sitemap.absent_page", "sitemap.unsupported_url")

# Rules that answer a question about the server. A file in a build cannot refuse
# anyone, so a static run does not claim to have checked it (D63).
LIVE_ONLY = ("access.blocked",)

# Statuses that mean "you may not have this", as opposed to "this is not here"
# or "try later". 402 is what Cloudflare's pay-per-crawl and its configurable
# AI block answer; it refuses the same way 403 does.
REFUSED = (401, 402, 403)

# The crawlers a live run impersonates, by behaviour, and the user-agent each
# sends. Taken from the categories in `references/sources.md` (Cloudflare's bot
# reference): every default member of a category is one the default policy in
# `references/llm-visibility.md` says must receive these three files. The
# strings are the operators' published ones; the edge matches on the token
# (`GPTBot`, `ClaudeBot`, ...), so a newer version number changes nothing.
AI_AGENTS: dict[str, tuple[str, str]] = {
    "GPTBot": ("training", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; GPTBot/1.1; +https://openai.com/gptbot"),
    "ClaudeBot": ("training", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"),
    "CCBot": ("training", "CCBot/2.0 (https://commoncrawl.org/faq/)"),
    "Meta-ExternalAgent": ("training", "meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)"),
    "Amazonbot": ("training", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Amazonbot/0.1; +https://developer.amazon.com/support/amazonbot)"),
    "Bytespider": ("training", "Mozilla/5.0 (Linux; Android 5.0) AppleWebKit/537.36 (KHTML, like Gecko) Mobile Safari/537.36 (compatible; Bytespider; spider-feedback@bytedance.com)"),
    "OAI-SearchBot": ("search", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot"),
    "Claude-SearchBot": ("search", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-SearchBot/1.0; +https://www.anthropic.com)"),
    "PerplexityBot": ("search", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)"),
    "ChatGPT-User": ("agent", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot"),
    "Claude-User": ("agent", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-User/1.0; +Claude-User@anthropic.com)"),
    "Perplexity-User": ("agent", "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Perplexity-User/1.0; +https://perplexity.ai/perplexity-user)"),
}

# The default probe set: every member of the three behaviours that the default
# policy in `references/llm-visibility.md` names first, so one run shows whether
# the edge distinguishes Training from Search from Agent. A site that wants the
# rest of the table names them in `[crawler_files] agents`.
DEFAULT_AGENTS: tuple[str, ...] = (
    "GPTBot", "ClaudeBot", "PerplexityBot", "CCBot",
    "OAI-SearchBot", "Claude-User", "Claude-SearchBot",
)

# The audit's own identity, the first requester for every file.
OWN_AGENT = "website-optimizer"

# The site policy this audit compares a declared Content-Signal against. It is
# the default from `references/llm-visibility.md`: search and agent access
# allowed, training refused by declaration. A site with a recorded different
# decision will see this finding and can accept it; the tool cannot read the
# site's reference file.
CONTENT_SIGNAL_POLICY: dict[str, str] = {"search": "yes", "ai-train": "no"}

FILES = ("robots.txt", "sitemap", "llms.txt")

CHECKS: tuple[str, ...] = (
    "robots.missing",
    "robots.blocks_site",
    "robots.blocks_asset",
    "robots.sitemap_missing",
    "robots.content_signal_conflict",
    "sitemap.missing",
    "sitemap.unreadable",
    "sitemap.empty",
    "sitemap.absent_page",
    "sitemap.unsupported_url",
    "llms.missing",
    "llms.empty",
    "access.blocked",
)


def _finding(rule_id, severity, message, observed, expected, subject, location):
    return {
        "rule_id": rule_id, "severity": severity, "message": message,
        "observed": observed, "expected": expected, "subject": subject,
        "location": location,
    }


def checks_for(has_build: bool, probed: bool = False) -> tuple[str, ...]:
    """The rules that can run against the chosen source.

    Derived from the same predicates that gate the rules themselves, so
    `rules_run` cannot describe a rule set the run did not have. `probed` is
    whether the files were requested from a server, which is the only way one
    can be refused.
    """
    skipped = (() if has_build else STATIC_ONLY) + (() if probed else LIVE_ONLY)
    return tuple(check for check in CHECKS if check not in skipped)


# --- robots.txt ------------------------------------------------------------

def groups(text: str) -> list[tuple[list[str], list[tuple[str, str]]]]:
    """The directive groups in a robots.txt, in file order.

    Each group is its user-agents and its rules. The shape matters because
    `Disallow: /` means something different under `User-agent: *` than under
    `User-agent: Googlebot`, and flattening the file would lose exactly that.
    """
    parsed: list[tuple[list[str], list[tuple[str, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []

    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field = field.strip().lower()
        value = value.strip()
        if field == "user-agent":
            if agents and rules:
                parsed.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
        elif field in ("disallow", "allow"):
            rules.append((field, value))

    if agents or rules:
        parsed.append((agents, rules))
    return parsed


def sitemap_directives(text: str) -> list[str]:
    """`Sitemap:` values, in file order. The site naming its own sitemap."""
    found: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.lower().startswith("sitemap:"):
            value = line.split(":", 1)[1].strip()
            if value:
                found.append(value)
    return found


def content_signals(text: str) -> list[tuple[list[str], dict[str, str]]]:
    """The `Content-Signal` declarations, with the user-agents they apply to.

    A signal is scoped like a rule: under `User-agent: *` it is the site's
    default, under a named crawler it overrides that crawler's. The directive is
    younger than robots.txt itself and has its own comma-separated grammar, so
    it is parsed separately instead of teaching `groups()` a field whose value
    is not a path.
    """
    parsed: list[tuple[list[str], dict[str, str]]] = []
    agents: list[str] = []
    signals: dict[str, str] = {}
    has_rules = False

    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field = field.strip().lower()
        if field == "user-agent":
            # A group ends at the next User-agent line once it has a directive.
            # Consecutive User-agent lines before any directive still share a
            # group, which is why this is a flag and not "was a signal seen":
            # a group with only a Disallow must not leak its agent into the
            # next group's Content-Signal.
            if has_rules:
                if signals and agents:
                    parsed.append((agents, signals))
                agents, signals, has_rules = [], {}, False
            agents.append(value.strip().lower())
        else:
            has_rules = True
            if field == "content-signal":
                for part in value.split(","):
                    name, separator, declared = part.partition("=")
                    if not separator:
                        continue
                    name = name.strip().lower()
                    declared = declared.strip().lower()
                    if name and declared:
                        signals[name] = declared

    if agents and signals:
        parsed.append((agents, signals))
    return parsed


def content_signal_conflicts(
        text: str, policy: dict[str, str] | None = None,
) -> list[tuple[list[str], str, str, str]]:
    """Declarations that contradict the policy, as (agents, name, got, expected).

    Only a declaration can contradict: a robots.txt without `Content-Signal`
    grants and restricts nothing, and is not reported. The policy's own
    `search=yes, ai-train=no` is therefore not required here; it is what a
    declared value is measured against.
    """
    expected = policy or CONTENT_SIGNAL_POLICY
    conflicts: list[tuple[list[str], str, str, str]] = []
    for agents, signals in content_signals(text):
        for name, wanted in expected.items():
            declared = signals.get(name)
            if declared is not None and declared != wanted:
                conflicts.append((agents, name, declared, wanted))
    return conflicts


def locks_out_everyone(text: str) -> bool:
    """Whether the file tells every crawler to stay out."""
    for agents, rules in groups(text):
        if "*" not in agents:
            continue
        if any(field == "disallow" and value in ("/", "*") for field, value in rules):
            return True
    return False


def blocked_assets(text: str) -> list[tuple[str, str]]:
    """Disallow rules that cut off delivery, with the agents they apply to.

    The agent is carried so the message can name it. Blocking CSS for one named
    crawler and blocking it for everyone are different decisions, and a reader who
    cannot see which one they are looking at cannot judge it.
    """
    blocked: list[tuple[str, str]] = []
    for agents, rules in groups(text):
        who = ", ".join(agents) or "(no user-agent line)"
        for field, value in rules:
            if field != "disallow":
                continue
            # `/` and `*` block everything and belong to the site rule; naming
            # them here as nine blocked asset paths would bury that finding.
            if value in ("", "/", "*"):
                continue
            prefix = "/" + value.lstrip("/").rstrip("/").lstrip("/")
            if any(prefix == p or prefix.startswith(p + "/") for p in ASSET_PREFIXES):
                blocked.append((who, value))
    return blocked


# --- sitemap ---------------------------------------------------------------

def read_sitemap(text: str, read_url: Callable[[str], str | None] | None,
                 max_index: int = 50, max_depth: int = 2) -> tuple[list[str], str | None, int]:
    """Every URL a sitemap lists, following an index when there is one.

    Returns the URLs, a problem and how many sitemaps named inside an index could
    not be read. The problem is `None`, `"unreadable"` when the document is not a
    sitemap at all or nothing of an index could be read, `"empty"` when it is a
    sitemap that lists nothing, or `"partial"` when some of an index's children
    were read and some were not.

    `"partial"` exists because it is the same failure as an unreadable sitemap one
    level down, and it is the harder one to notice: the readable children look
    like a complete sitemap, so coverage computed from them alone would report
    every page listed only in the missing children as absent. Found by review, not
    by a test, which is why the test was added at the same time as the state.
    """
    if text is None:
        return [], None, 0

    root_locs = sitemaps.locs(text)
    if not root_locs:
        if not sitemaps.looks_like_markup(text):
            return [], "unreadable", 0
        return [], "empty", 0

    if not sitemaps.is_index(text):
        return root_locs, None, 0

    if read_url is None:
        return [], "unreadable", 0

    collected: list[str] = []
    unread = 0
    read_any = False
    seen: set[str] = set()
    queue: list[tuple[str, int]] = [(loc, 1) for loc in root_locs]

    while queue and len(seen) < max_index:
        current, depth = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        body = read_url(current)
        if not body:
            unread += 1
            continue
        read_any = True
        entries = sitemaps.locs(body)
        if not entries:
            continue
        if sitemaps.is_index(body):
            if depth < max_depth:
                queue.extend((loc, depth + 1) for loc in entries)
            continue
        collected.extend(entries)

    if not read_any:
        return [], "unreadable", unread
    if unread:
        return collected, "partial", unread
    return collected, None, 0


def audit_sources(*, robots: str | None, sitemap: str | None, llms: str | None,
                  read_url: Callable[[str], str | None] | None = None,
                  pages: list | None = None, served: set[str] | None = None,
                  host: str = "",
                  access: dict[str, list[dict]] | None = None) -> dict[str, Any]:
    """Run every rule over the three documents.

    `pages` and `served` are the build's answers; pass `None` for either when
    there is no build, and the two rules that need one stay silent rather than
    guessing.

    `access` is the server's answer: for each of `FILES`, the requests that were
    refused, each `{"agent", "category", "status", "detail"}`. `None` means the
    files were not requested from a server and `access.blocked` did not run. A
    file the audit's own request was refused is reported as blocked, not as
    missing: it may well be there, and saying it is absent sends the reader to
    the build when the cause is the edge.
    """
    findings: list[dict] = []

    has_build = pages is not None and served is not None
    probed = access is not None
    refusals = access or {}
    own_refused = {name for name in FILES
                   if any(r["agent"] == OWN_AGENT and r["category"] == "audit"
                          for r in refusals.get(name, []))}

    # --- access
    for name in FILES:
        refused = refusals.get(name, [])
        if not refused:
            continue
        # A site may name more than one sitemap, and D37's fallback may have
        # read another. One finding per URL keeps the subject a document the
        # reader can actually request, instead of the conventional file name.
        by_url: dict[str, list[dict]] = {}
        for record in refused:
            by_url.setdefault(record.get("url", ""), []).append(record)
        for url, group in by_url.items():
            observed = "; ".join(
                f"{r['agent']} ({r['category']}): {r['status']}"
                + (f" {r['detail']}" if r.get("detail") else "")
                for r in group)
            file_label = "the sitemap" if name == "sitemap" else name
            where = f" ({url})" if name == "sitemap" and url else ""
            subject = (url if name == "sitemap" and url
                       else "sitemap.xml" if name == "sitemap" else name)
            findings.append(_finding(
                "access.blocked", CRITICAL,
                f"{file_label}{where} is refused to {len(group)} requester(s): "
                f"{observed}. robots.txt states what is allowed, the sitemap lists "
                f"what is there, and llms.txt is the entry point for assistants; a "
                f"crawler refused one cannot read that answer, and a training crawler "
                f"refused robots.txt cannot read the Disallow meant for it. "
                f"The default is 200 for every crawler (llm-visibility.md); a refusal "
                f"here is usually an edge setting — AI Crawl Control, Bot Preference "
                f"Sync, Bot Fight Mode, Browser Integrity Check (1010) — not the origin. "
                f"A request sent with a crawler's user-agent from this machine shows "
                f"how the edge treats that user-agent, not how it treats the "
                f"operator's verified IPs.",
                observed, "200 for every crawler", subject, "edge / server"))

    # --- robots.txt
    if robots is None and "robots.txt" in own_refused:
        pass  # refused, not absent: reported as access.blocked above
    elif robots is None:
        findings.append(_finding(
            "robots.missing", WARNING,
            "No robots.txt. Nothing is blocked by it, and nothing is guided by it "
            "either — in particular the sitemap is not discoverable through it.",
            None, "a robots.txt", "robots.txt", "site root"))
    else:
        if locks_out_everyone(robots):
            findings.append(_finding(
                "robots.blocks_site", CRITICAL,
                "robots.txt disallows the whole site for every crawler. The site "
                "looks healthy and cannot be indexed. The usual cause is a staging "
                "lock that was never lifted.",
                "/", "crawlable", "robots.txt", "robots.txt > Disallow"))
        for who, value in blocked_assets(robots):
            findings.append(_finding(
                "robots.blocks_asset", WARNING,
                f"robots.txt disallows '{value}' for {who}, which is delivery rather "
                f"than content. A crawler that cannot fetch the CSS or the images "
                f"cannot render the page, and a page it cannot render is not indexed "
                f"well.",
                value, "assets crawlable", "robots.txt", "robots.txt > Disallow"))
        if not sitemap_directives(robots):
            findings.append(_finding(
                "robots.sitemap_missing", WARNING,
                "robots.txt names no sitemap. The `Sitemap:` line is the cheapest "
                "indexing win there is: it is how a crawler finds the sitemap "
                "without anyone submitting it.",
                0, ">= 1 Sitemap: line", "robots.txt", "robots.txt"))
        for agents, name, declared, expected in content_signal_conflicts(robots):
            who = ", ".join(agents) or "(no user-agent line)"
            detail = {
                "ai-train": "That grants AI training; the default policy refuses "
                            "training and reserves that decision for a recorded "
                            "per-site exception.",
                "search": "That denies search indexing; the default policy allows "
                          "search, and a site that cannot be searched cannot be "
                          "cited.",
            }.get(name, "")
            findings.append(_finding(
                "robots.content_signal_conflict", WARNING,
                f"robots.txt declares Content-Signal `{name}={declared}` for {who}, "
                f"which contradicts the default policy `{name}={expected}`. {detail}",
                f"{who}: {name}={declared}", f"Content-Signal: {name}={expected}",
                "robots.txt", "robots.txt > Content-Signal"))

    # --- sitemap
    found = sitemap is not None
    sitemap_urls: list[str] = []
    problem: str | None = None
    unread = 0
    if sitemap is None and "sitemap" in own_refused:
        pass  # refused, not absent
    elif sitemap is None:
        findings.append(_finding(
            "sitemap.missing", WARNING,
            "No XML sitemap. Crawling still happens through links, but a sitemap is "
            "how a crawler learns about pages nothing links to yet.",
            None, "a sitemap", "sitemap.xml", "site root"))
    else:
        sitemap_urls, problem, unread = read_sitemap(sitemap, read_url)
        if problem == "unreadable":
            findings.append(_finding(
                "sitemap.unreadable", CRITICAL,
                "The sitemap is not a sitemap: it was found, and it contains no "
                "`<loc>` entries and no sitemap root element. A host answering every "
                "path with its own page produces exactly this.",
                None, "<urlset> or <sitemapindex>", "sitemap.xml", "sitemap"))
        elif problem == "partial":
            findings.append(_finding(
                "sitemap.unreadable", CRITICAL,
                f"The sitemap could not be read in full: {unread} of the sitemaps it "
                f"names could not be fetched. No coverage is claimed from it — the "
                f"parts that did load look complete and are not.",
                unread, "every named sitemap readable", "sitemap.xml", "sitemapindex"))
        elif problem == "empty" or not sitemap_urls:
            findings.append(_finding(
                "sitemap.empty", CRITICAL,
                "The sitemap lists no URLs. It parses, and it says the site has "
                "nothing to index.",
                0, ">= 1 URL", "sitemap.xml", "sitemap"))

    # Coverage is claimed only from a sitemap that was read *in full*. Reporting
    # every page as absent because the sitemap failed to parse — or because half
    # of an index did not load — would be the loudest wrong answer available here.
    covered = found and problem is None and bool(sitemap_urls)

    if covered and has_build:
        for url in sitemap_urls:
            path = urls.path_of(url, host)
            if path is None:
                findings.append(_finding(
                    "sitemap.unsupported_url", CRITICAL,
                    f"The sitemap lists {url}, which is on another host. A sitemap "
                    f"may only list URLs of the site it belongs to.",
                    url, "a URL on this host", url, "sitemap > loc"))
            elif path not in served:
                findings.append(_finding(
                    "sitemap.unsupported_url", CRITICAL,
                    f"The sitemap lists {url}, which the build does not serve. A "
                    f"sitemap that names a 404 asks a crawler to fetch a page that "
                    f"does not exist.",
                    url, "a URL the build output serves", url, "sitemap > loc"))

    compared = 0
    if covered and has_build:
        listed = {k for k in (urls.path_of(u, host) for u in sitemap_urls) if k}
        for page in pages:
            if page.is_404:
                continue
            if page.robots and "noindex" in page.robots.lower():
                continue
            compared += 1
            if not (urls.page_urls(page.source) & listed):
                findings.append(_finding(
                    "sitemap.absent_page", WARNING,
                    f"{page.source} is built but appears in no sitemap. Either it "
                    f"should be listed, or it is not meant to be indexed and should "
                    f"say so with a noindex.",
                    None, "listed in the sitemap", page.source, "sitemap"))

    # --- llms.txt
    if llms is None and "llms.txt" in own_refused:
        pass  # refused, not absent
    elif llms is None:
        findings.append(_finding(
            "llms.missing", WARNING,
            "No llms.txt. It is a young convention rather than a standard, and no "
            "crawler needs it — but a site that wants an assistant to read the "
            "right pages has nothing to point at without one.",
            None, "an llms.txt", "llms.txt", "site root"))
    elif "](" not in llms:
        findings.append(_finding(
            "llms.empty", WARNING,
            "llms.txt contains no links. The convention is a list of the pages "
            "worth reading; a file without one says nothing.",
            0, ">= 1 link", "llms.txt", "llms.txt"))

    return {
        "findings": findings,
        "rules_run": list(checks_for(has_build, probed)),
        "sitemap_found": found,
        "sitemap_urls": len(sitemap_urls),
        "robots_found": robots is not None,
        "llms_found": llms is not None,
        # Pages the coverage rule actually compared: a `noindex` page and the 404
        # page are exempt, so counting them would overstate what was looked at.
        "checked_pages": compared,
        "blocked_files": sum(1 for name in FILES if refusals.get(name)),
    }


# --- sources ---------------------------------------------------------------

def _read_build_file(root: Path, url: str, host: str) -> str | None:
    """A sitemap URL, read as a file in the build output."""
    key = urls.path_of(url, host)
    if key is None:
        return None
    candidate = root / key.lstrip("/")
    if candidate.is_file():
        return candidate.read_text(encoding="utf-8", errors="replace")
    return None


OWN_USER_AGENT = f"Mozilla/5.0 (compatible; {TOOL_NAME}/{TOOL_VERSION})"

_CLOUDFLARE_CODE = re.compile(r"error code:\s*(\d{4})", re.IGNORECASE)


def _refusal_detail(body: str, headers) -> str:
    """What the refusal says about who refused, when it says anything.

    Cloudflare answers its own blocks with a short body naming a four-digit code;
    1010 is Browser Integrity Check judging the user-agent, which on Pages
    domains applies even where the zone has it switched off.
    """
    match = _CLOUDFLARE_CODE.search(body or "")
    if match:
        code = match.group(1)
        return f"(Cloudflare {code}{', Browser Integrity Check' if code == '1010' else ''})"
    mitigated = headers.get("cf-mitigated") if headers is not None else None
    if mitigated:
        return f"(Cloudflare {mitigated})"
    return ""


def _request(url: str, user_agent: str) -> tuple[int | None, str | None, str]:
    """One GET: the status, the body when it succeeded, and what a refusal says.

    The status is `None` when no HTTP answer arrived at all. Kept apart from the
    rules so a refusal and an absence stay two different results — the
    distinction this capability once lost by turning every failure into `None`.
    """
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read().decode("utf-8", "replace"), ""
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(4096).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - the status is the answer; the body only annotates it
            body = ""
        return exc.code, None, _refusal_detail(body, exc.headers)
    except Exception:  # noqa: BLE001 - no answer is "not readable", which is a finding
        return None, None, ""


class _OwnFetcher:
    """The audit's own requests: cached, and remembering which were refused.

    `_first_sitemap` can name the same candidate twice (a `Sitemap:` line that
    is also a known name). One GET is enough: the answer cannot change inside a
    run without the run reporting two different sites.
    """

    def __init__(self) -> None:
        self.refused: dict[str, dict] = {}
        self._bodies: dict[str, str | None] = {}

    def __call__(self, url: str) -> str | None:
        if url not in self._bodies:
            status, body, detail = _request(url, OWN_USER_AGENT)
            self._bodies[url] = body
            if status in REFUSED:
                self.refused[url] = {"agent": OWN_AGENT, "category": "audit",
                                     "status": status, "detail": detail}
        return self._bodies[url]


def resolve_agents(settings: dict | None) -> list[tuple[str, str, str]]:
    """`(name, category, user_agent)` for each crawler a live run impersonates.

    A name from `AI_AGENTS` brings its category and published user-agent; an
    override in `user_agents` replaces the string; any other name is sent as a
    minimal `compatible;` token and reported as `custom`.
    """
    settings = settings or {}
    names = settings.get("agents")
    if names is None:
        names = DEFAULT_AGENTS
    overrides = settings.get("user_agents") or {}
    resolved = []
    for name in names:
        category, user_agent = AI_AGENTS.get(name, ("custom", f"Mozilla/5.0 (compatible; {name})"))
        resolved.append((name, category, overrides.get(name, user_agent)))
    return resolved


def probe_access(targets: dict[str, list[str]], agents: list[tuple[str, str, str]],
                 own_refused: dict[str, dict]) -> dict[str, list[dict]]:
    """Request each target once per crawler and keep the refusals.

    `targets` maps each of `FILES` to the URLs worth asking about. The sitemap
    may have more than one: the site can name several, and D37's fallback can
    have read a different one than the site named. Only refusals are kept: a
    404 for one crawler is the same 404 everyone gets, and a timeout says
    nothing about policy.
    """
    access: dict[str, list[dict]] = {}
    for name in FILES:
        refused: list[dict] = []
        for url in targets[name]:
            if url in own_refused:
                refused.append({**own_refused[url], "url": url})
            for agent, category, user_agent in agents:
                status, _body, detail = _request(url, user_agent)
                if status in REFUSED:
                    refused.append({"agent": agent, "category": category,
                                    "status": status, "detail": detail, "url": url})
        access[name] = refused
    return access


def _first_sitemap(directives: list[str], read: Callable[[str], str | None],
                   absolute: Callable[[str], str]) -> tuple[str, str] | None:
    """The site's sitemap, found the way D37 says: robots first, then convention."""
    for value in directives:
        url = absolute(value)
        body = read(url)
        if body is not None:
            return url, body
    for name in sitemaps.KNOWN_NAMES:
        url = absolute(name)
        body = read(url)
        if body is not None:
            return url, body
    return None


def run(config, live: bool = False, run: str | None = None, **_ignored) -> dict[str, Any]:
    """Read the three documents from the build output, or from the live site."""
    access = None
    agents: list[tuple[str, str, str]] = []
    if live:
        base = config.site_url.rstrip("/")
        fetch = _OwnFetcher()
        read_url = fetch
        absolute = lambda u: u if "://" in u else urljoin(base + "/", u.lstrip("/"))  # noqa: E731
        robots = fetch(base + "/robots.txt")
        llms = fetch(base + "/llms.txt")
        directives = sitemap_directives(robots or "") if robots else []
        found = _first_sitemap(directives, fetch, absolute)
        # Probe every sitemap the site names, plus the one D37's fallback read
        # when that is a different URL. With no directive and no readable
        # sitemap, only the conventional name is a candidate: a 403 on an
        # unrelated known name is not the site's sitemap.
        sitemap_targets: list[str] = []
        for value in directives:
            url = absolute(value)
            if url not in sitemap_targets:
                sitemap_targets.append(url)
        if found and found[0] not in sitemap_targets:
            sitemap_targets.append(found[0])
        if not sitemap_targets:
            sitemap_targets.append(absolute("sitemap.xml"))
        agents = resolve_agents(getattr(config, "crawler_files", None))
        access = probe_access(
            {"robots.txt": [base + "/robots.txt"], "sitemap": sitemap_targets,
             "llms.txt": [base + "/llms.txt"]},
            agents, fetch.refused)
        source = {"kind": "live_site", "path": None}
        pages, served, ignored = None, None, 0
    else:
        page_set = pages_module.resolve(config, live=False)
        root = pages_module.find_static_dir(config.static_dir)
        read_url = lambda url: _read_build_file(root, url, config.domain)  # noqa: E731
        robots = _read_build_file(root, "/robots.txt", config.domain)
        llms = _read_build_file(root, "/llms.txt", config.domain)
        found = _first_sitemap(
            sitemap_directives(robots or "") if robots else [],
            read_url, lambda u: u,
        )
        source = page_set.source
        pages, served, ignored = page_set.pages, urls.served(root), page_set.ignored

    result = audit_sources(
        robots=robots,
        sitemap=found[1] if found else None,
        llms=llms,
        read_url=read_url,
        pages=pages,
        served=served,
        host=config.domain,
        access=access,
    )

    findings = result["findings"]
    critical = sum(1 for f in findings if f["severity"] == CRITICAL)

    return {
        "report_version": REPORT_VERSION,
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION},
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "crawl_mode": "live" if live else "static",
        "site": {"url": config.site_url, "domain": config.domain},
        "capability": "crawler-files",
        "source": source,
        "rules_run": result["rules_run"],
        "summary": {
            "robots_found": result["robots_found"],
            "sitemap_found": result["sitemap_found"],
            "sitemap_urls": result["sitemap_urls"],
            "llms_found": result["llms_found"],
            "checked_pages": result["checked_pages"],
            "agents_probed": len(agents),
            "blocked_files": result["blocked_files"],
            "total_critical_issues": critical,
            "total_warnings": len(findings) - critical,
        },
        "findings": findings,
    }
