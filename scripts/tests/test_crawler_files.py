"""What a site publishes about itself: robots.txt, its sitemap, llms.txt.

The rules that matter most here are the ones about *not claiming* things:

- Coverage is not reported when the sitemap could not be read. A sitemap that
  fails to parse would otherwise make every page on the site look absent from it,
  which is a confident wrong answer about a hundred pages.
- An empty sitemap and an unreadable one are different defects. The first means
  the generator emitted nothing; the second means a soft 404 answered the request
  with a page.
- `Disallow: /` for one agent is not `Disallow: /` for everyone.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wo import jsonschema  # noqa: E402
from wo.capabilities.crawler_files import audit as cf  # noqa: E402
from wo.config import SiteConfig  # noqa: E402
from wo.page import Page, extract_page  # noqa: E402

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "crawler-files-report.schema.json"

URLSET = ('<?xml version="1.0" encoding="utf-8"?>'
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{}</urlset>')
EMPTY_URLSET = URLSET.format("")
INDEX = ('<?xml version="1.0" encoding="utf-8"?>'
         '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
         "<sitemap><loc>{}</loc></sitemap></sitemapindex>")
GOOD_ROBOTS = "User-agent: *\nDisallow: /admin/\n\nSitemap: https://example.com/sitemap.xml\n"
NO_SITEMAP_ROBOTS = "User-agent: *\nDisallow: /admin/\n"


def _index_of(*urls: str) -> str:
    entries = "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in urls)
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + entries + "</sitemapindex>")


def _urlset(*urls: str) -> str:
    return URLSET.format("".join(f"<url><loc>{u}</loc></url>" for u in urls))


def _ids(result):
    return sorted(f["rule_id"] for f in result["findings"])


def _by_rule(result, rule_id):
    return [f for f in result["findings"] if f["rule_id"] == rule_id]


def _refusal(agent, status=403, detail="", category="training", url=""):
    return {"agent": agent, "category": category, "status": status,
            "detail": detail, "url": url}


class FakeServer:
    """Stands in for `_request`: answers by URL path and user-agent token.

    `refuse` maps a user-agent token to the paths it is refused, with the
    status and detail the edge gives. Everything in `files` is served with 200
    to everyone else; anything else is a 404. Every request is recorded, so a
    test can say who was asked for what.
    """

    def __init__(self, files, refuse=None):
        self.files = files
        self.refuse = refuse or {}
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url, user_agent):
        path = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
        self.calls.append((path, user_agent))
        for token, (paths, status, detail) in self.refuse.items():
            if token in user_agent and path in paths:
                return status, None, detail
        if path in self.files:
            return 200, self.files[path], ""
        return 404, None, ""


def _live_config(agents=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
    config = SiteConfig(site_url="https://example.com", domain="example.com",
                        static_dir=root, workspace_root=root)
    if agents is not None:
        config.crawler_files = {"agents": agents, "user_agents": {}}
    return config


SITE_FILES = {
    "/robots.txt": GOOD_ROBOTS,
    "/sitemap.xml": _urlset("https://example.com/"),
    "/llms.txt": "# Example\n\n- [Home](https://example.com/)\n",
}


class RobotsTest(unittest.TestCase):
    def test_a_missing_robots_file_is_a_warning(self):
        result = cf.audit_sources(robots=None, sitemap=None, llms=None)
        findings = _by_rule(result, "robots.missing")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "warning")

    def test_disallow_all_is_critical(self):
        result = cf.audit_sources(robots="User-agent: *\nDisallow: /\n", sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "robots.blocks_site")[0]["severity"], "critical")

    def test_disallowing_a_path_is_not_disallowing_the_site(self):
        result = cf.audit_sources(robots="User-agent: *\nDisallow: /admin/\n",
                                  sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "robots.blocks_site"), [])

    def test_disallow_all_for_one_agent_is_not_disallow_all(self):
        """`Disallow: /` for Googlebot alone is a deliberate exclusion, not a lockout."""
        result = cf.audit_sources(robots="User-agent: Googlebot\nDisallow: /\n",
                                  sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "robots.blocks_site"), [])

    def test_blocking_assets_is_reported(self):
        result = cf.audit_sources(robots="User-agent: *\nDisallow: /css/\nDisallow: /js/\n",
                                  sitemap=None, llms=None)
        blocked = {f["observed"] for f in _by_rule(result, "robots.blocks_asset")}
        self.assertEqual(blocked, {"/css/", "/js/"})

    def test_the_agent_a_block_applies_to_is_named(self):
        """Blocking CSS for one crawler and for everyone are different decisions."""
        site_wide = cf.audit_sources(robots="User-agent: *\nDisallow: /css/\n",
                                     sitemap=None, llms=None)
        one_agent = cf.audit_sources(robots="User-agent: Googlebot\nDisallow: /css/\n",
                                     sitemap=None, llms=None)
        self.assertIn("for *", _by_rule(site_wide, "robots.blocks_asset")[0]["message"])
        self.assertIn("googlebot", _by_rule(one_agent, "robots.blocks_asset")[0]["message"])

    def test_a_sitemap_directive_is_required_but_not_invented(self):
        with_directive = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=None, llms=None)
        self.assertEqual(_by_rule(with_directive, "robots.sitemap_missing"), [])
        without = cf.audit_sources(robots="User-agent: *\nDisallow: /admin/\n",
                                   sitemap=None, llms=None)
        self.assertEqual(len(_by_rule(without, "robots.sitemap_missing")), 1)

    def test_a_missing_robots_file_does_not_also_report_a_missing_directive(self):
        result = cf.audit_sources(robots=None, sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "robots.sitemap_missing"), [])


class ContentSignalTest(unittest.TestCase):
    """`robots.content_signal_conflict`: a declaration measured against the policy."""

    @staticmethod
    def _robots(signal: str, agents: str = "*") -> str:
        return f"User-agent: {agents}\nContent-Signal: {signal}\nAllow: /\n"

    def test_the_policy_signal_is_silent(self):
        result = cf.audit_sources(
            robots=self._robots("search=yes, ai-train=no, use=reference"),
            sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "robots.content_signal_conflict"), [])

    def test_no_declaration_is_not_a_conflict(self):
        """Absence grants and restricts nothing, so it is not a contradiction."""
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "robots.content_signal_conflict"), [])

    def test_ai_train_yes_contradicts_the_policy(self):
        result = cf.audit_sources(robots=self._robots("ai-train=yes"),
                                  sitemap=None, llms=None)
        findings = _by_rule(result, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "warning")
        self.assertIn("*: ai-train=yes", findings[0]["observed"])
        self.assertIn("ai-train=no", findings[0]["expected"])

    def test_search_no_contradicts_the_policy(self):
        result = cf.audit_sources(robots=self._robots("search=no"),
                                  sitemap=None, llms=None)
        findings = _by_rule(result, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertIn("*: search=no", findings[0]["observed"])

    def test_case_and_spacing_do_not_hide_a_conflict(self):
        result = cf.audit_sources(
            robots="user-agent: *\ncontent-signal: SEARCH = NO\n",
            sitemap=None, llms=None)
        findings = _by_rule(result, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertIn("search=no", findings[0]["observed"])

    def test_a_named_agent_can_reverse_the_default(self):
        robots = ("User-agent: *\nContent-Signal: ai-train=no\nAllow: /\n\n"
                  "User-agent: GPTBot\nContent-Signal: ai-train=yes\nAllow: /\n")
        result = cf.audit_sources(robots=robots, sitemap=None, llms=None)
        findings = _by_rule(result, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertIn("gptbot: ai-train=yes", findings[0]["observed"])

    def test_a_signal_is_not_attributed_to_the_next_group(self):
        """The parser must close a signal-only group at the next User-agent line."""
        robots = ("User-agent: GPTBot\nContent-Signal: ai-train=yes\n\n"
                  "User-agent: ClaudeBot\nContent-Signal: ai-train=no\n")
        result = cf.audit_sources(robots=robots, sitemap=None, llms=None)
        findings = _by_rule(result, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertIn("gptbot: ai-train=yes", findings[0]["observed"])
        self.assertNotIn("claudebot", findings[0]["observed"])

    def test_a_rule_only_group_does_not_leak_its_agent(self):
        """GPTBot's Disallow group must not become part of ClaudeBot's signal."""
        robots = ("User-agent: GPTBot\nDisallow: /\n"
                  "User-agent: ClaudeBot\nContent-Signal: ai-train=yes\n")
        result = cf.audit_sources(robots=robots, sitemap=None, llms=None)
        findings = _by_rule(result, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertIn("claudebot: ai-train=yes", findings[0]["observed"])
        self.assertNotIn("gptbot", findings[0]["observed"])

    def test_consecutive_user_agents_share_a_signal(self):
        """Consecutive User-agent lines before a directive are one group."""
        robots = ("User-agent: GPTBot\nUser-agent: ClaudeBot\n"
                  "Content-Signal: ai-train=yes\n")
        result = cf.audit_sources(robots=robots, sitemap=None, llms=None)
        findings = _by_rule(result, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertIn("gptbot, claudebot: ai-train=yes", findings[0]["observed"])

    def test_both_policy_fields_are_reported_separately(self):
        result = cf.audit_sources(robots=self._robots("search=no, ai-train=yes"),
                                  sitemap=None, llms=None)
        observed = {f["observed"] for f in _by_rule(result, "robots.content_signal_conflict")}
        self.assertEqual(observed, {"*: search=no", "*: ai-train=yes"})

    def test_the_rule_runs_in_both_sources(self):
        static = cf.audit_sources(robots=self._robots("ai-train=yes"),
                                  sitemap=None, llms=None)
        live = cf.audit_sources(robots=self._robots("ai-train=yes"), sitemap=None,
                                llms=None, access={name: [] for name in cf.FILES})
        self.assertIn("robots.content_signal_conflict", static["rules_run"])
        self.assertIn("robots.content_signal_conflict", live["rules_run"])


class SitemapTest(unittest.TestCase):
    def test_a_missing_sitemap_is_a_warning(self):
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "sitemap.missing")[0]["severity"], "warning")

    def test_an_unreadable_sitemap_is_critical(self):
        """A host that answers with its own HTML page, not a sitemap."""
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap="<html><body>404</body></html>",
                                  llms=None)
        self.assertEqual(_by_rule(result, "sitemap.unreadable")[0]["severity"], "critical")

    def test_an_empty_sitemap_is_critical_and_is_not_an_unreadable_one(self):
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=EMPTY_URLSET, llms=None)
        self.assertEqual(_ids(result).count("sitemap.empty"), 1)
        self.assertEqual(_by_rule(result, "sitemap.unreadable"), [])

    def test_an_index_is_followed_to_the_sitemaps_it_names(self):
        child = "https://example.com/sitemap-pages.xml"
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=INDEX.format(child), llms=None,
            read_url=lambda url: _urlset("https://example.com/a/") if url == child else None,
        )
        self.assertEqual(result["sitemap_urls"], 1)

    def test_a_page_absent_from_the_sitemap_is_reported(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://example.com/a/"), llms=None,
            pages=[Page(source="a/index.html"), Page(source="b/index.html")],
            served={"/a", "/b"}, host="example.com")
        absent = _by_rule(result, "sitemap.absent_page")
        self.assertEqual([f["subject"] for f in absent], ["b/index.html"])
        self.assertEqual(absent[0]["severity"], "warning")

    def test_an_unreadable_sitemap_does_not_report_every_page_as_absent(self):
        """The interaction worth guarding: no coverage claim from a failed read."""
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap="<html>nope</html>", llms=None,
            pages=[Page(source=f"p{i}/index.html") for i in range(5)], host="example.com")
        self.assertEqual(_by_rule(result, "sitemap.absent_page"), [])

    def test_a_missing_sitemap_does_not_report_every_page_as_absent_either(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=None, llms=None,
            pages=[Page(source="a/index.html")], host="example.com")
        self.assertEqual(_by_rule(result, "sitemap.absent_page"), [])

    def test_the_404_page_and_a_noindex_page_are_exempt(self):
        """Neither belongs in a sitemap, so their absence is not a defect."""
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://example.com/a/"), llms=None,
            pages=[Page(source="a/index.html"), Page(source="404.html", is_404=True),
                   Page(source="secret/index.html", robots="noindex, follow")],
            served={"/a"}, host="example.com")
        self.assertEqual(_by_rule(result, "sitemap.absent_page"), [])

    def test_a_sitemap_url_the_build_does_not_serve_is_critical(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://example.com/a/",
                                                "https://example.com/gone/"),
            llms=None, pages=[Page(source="a/index.html")], served={"/a"},
            host="example.com")
        findings = _by_rule(result, "sitemap.unsupported_url")
        # The subject is the URL as the sitemap writes it, not the resolved path:
        # that is the string somebody has to find and change, and a sitemap entry
        # has exactly one spelling where a link can have several.
        self.assertEqual([f["subject"] for f in findings],
                         ["https://example.com/gone/"])
        self.assertEqual(findings[0]["severity"], "critical")

    def test_a_sitemap_naming_another_site_is_reported(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://other.example/x/"),
            llms=None, pages=[], served=set(), host="example.com")
        findings = _by_rule(result, "sitemap.unsupported_url")
        self.assertEqual(len(findings), 1)
        self.assertIn("other.example", findings[0]["message"])

    def test_a_partially_readable_index_claims_no_coverage(self):
        """Found by review, and it is D56 one level down.

        An index naming two child sitemaps, one of which cannot be fetched, looks
        complete from the child that did load. Coverage computed from it alone
        reported every page listed only in the missing child as absent from the
        sitemap — the same hundred-plausible-findings failure the rule above this
        one exists to prevent, arriving through a different door.
        """
        index = _index_of("https://example.com/a.xml", "https://example.com/b.xml")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<p>home</p>", encoding="utf-8")
            (root / "b" / "index.html").parent.mkdir(parents=True)
            (root / "b" / "index.html").write_text("<p>b</p>", encoding="utf-8")
            pages = [
                extract_page(root / "index.html", "index.html"),
                extract_page(root / "b" / "index.html", "b/index.html"),
            ]
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=index, llms=None, pages=pages,
            served={"/", "/b"},
            read_url=lambda url: _urlset("https://example.com/")
            if url.endswith("a.xml") else None,
            host="example.com")
        self.assertEqual(_by_rule(result, "sitemap.absent_page"), [])
        self.assertEqual(result["checked_pages"], 0)
        partial = _by_rule(result, "sitemap.unreadable")
        self.assertEqual(len(partial), 1)
        self.assertIn("could not be read in full", partial[0]["message"])

    def test_checked_pages_counts_only_what_was_compared(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://example.com/a/"), llms=None,
            pages=[Page(source="a/index.html"), Page(source="404.html", is_404=True),
                   Page(source="s/index.html", robots="noindex")],
            served={"/a"}, host="example.com")
        self.assertEqual(result["checked_pages"], 1)

    def test_coverage_is_not_claimed_without_a_build(self):
        """Live mode has no build, so the two build-only rules cannot run.

        The live path passes both as `None`. Passing only one would be a caller
        that has half a build, which does not happen — `run()` takes both from the
        same branch.
        """
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://example.com/a/"), llms=None,
            pages=None, served=None, host="example.com")
        self.assertEqual(_by_rule(result, "sitemap.absent_page"), [])
        self.assertEqual(_by_rule(result, "sitemap.unsupported_url"), [])
        self.assertEqual(result["checked_pages"], 0)


class LlmsTest(unittest.TestCase):
    def test_a_missing_llms_file_is_a_warning(self):
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=None, llms=None)
        self.assertEqual(_by_rule(result, "llms.missing")[0]["severity"], "warning")

    def test_a_file_with_no_links_is_empty(self):
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=None, llms="# Title\n\nProse.\n")
        self.assertEqual(_ids(result).count("llms.empty"), 1)

    def test_a_file_with_links_is_silent(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=None,
            llms="# Title\n\n- [About](https://example.com/about/)\n")
        self.assertEqual(_by_rule(result, "llms.missing"), [])
        self.assertEqual(_by_rule(result, "llms.empty"), [])


class AccessRuleTest(unittest.TestCase):
    """`access.blocked`: a refusal is its own finding, and never a missing file."""

    def test_a_refused_crawler_is_one_critical_finding_per_file(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://example.com/"), llms="- [a](b)",
            access={"robots.txt": [_refusal("GPTBot"), _refusal("CCBot")],
                    "sitemap": [], "llms.txt": [_refusal("GPTBot")]})
        blocked = _by_rule(result, "access.blocked")
        self.assertEqual(sorted(f["subject"] for f in blocked), ["llms.txt", "robots.txt"])
        self.assertTrue(all(f["severity"] == "critical" for f in blocked))
        robots = next(f for f in blocked if f["subject"] == "robots.txt")
        self.assertIn("GPTBot (training): 403", robots["observed"])
        self.assertIn("CCBot (training): 403", robots["observed"])
        self.assertEqual(result["blocked_files"], 2)

    def test_a_sitemap_finding_names_the_url_that_was_refused(self):
        result = cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=None, llms=None,
            access={"robots.txt": [], "llms.txt": [],
                    "sitemap": [_refusal("GPTBot", url="https://example.com/sitemap_index.xml")]})
        finding = _by_rule(result, "access.blocked")[0]
        self.assertEqual(finding["subject"], "https://example.com/sitemap_index.xml")
        self.assertIn("https://example.com/sitemap_index.xml", finding["message"])

    def test_the_audit_refused_is_blocked_not_missing(self):
        """The defect this rule exists for: a 403 used to read as `llms.missing`."""
        result = cf.audit_sources(
            robots=None, sitemap=None, llms=None,
            access={name: [_refusal(cf.OWN_AGENT, category="audit")] for name in cf.FILES})
        self.assertEqual(_ids(result), ["access.blocked"] * 3)

    def test_a_file_that_is_absent_is_still_missing(self):
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=None, llms=None,
                                  access={name: [] for name in cf.FILES})
        self.assertEqual(len(_by_rule(result, "llms.missing")), 1)
        self.assertEqual(_by_rule(result, "access.blocked"), [])

    def test_the_cloudflare_code_is_named(self):
        self.assertEqual(cf._refusal_detail("Error code: 1010", None),
                         "(Cloudflare 1010, Browser Integrity Check)")
        self.assertEqual(cf._refusal_detail("error code: 1020", None), "(Cloudflare 1020)")
        self.assertEqual(cf._refusal_detail("<html>Forbidden</html>", {}), "")

    def test_a_static_run_does_not_declare_the_access_rule(self):
        result = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=None, llms=None)
        self.assertNotIn("access.blocked", result["rules_run"])


class LivePathTest(unittest.TestCase):
    """`run(live=True)` against a fake server: who is asked for what, and what is reported."""

    def _run(self, server, agents=None):
        with mock.patch.object(cf, "_request", server):
            return cf.run(_live_config(agents), live=True)

    def test_every_file_is_requested_as_every_default_crawler(self):
        server = FakeServer(SITE_FILES)
        report = self._run(server)
        for path in ("/robots.txt", "/sitemap.xml", "/llms.txt"):
            asked = {ua for p, ua in server.calls if p == path}
            for name in cf.DEFAULT_AGENTS:
                self.assertTrue(any(name in ua for ua in asked), f"{name} never asked for {path}")
        self.assertEqual(report["summary"]["agents_probed"], len(cf.DEFAULT_AGENTS))
        self.assertEqual(report["findings"], [])
        self.assertIn("access.blocked", report["rules_run"])

    def test_the_default_set_is_the_seven_named_crawlers(self):
        self.assertEqual(cf.DEFAULT_AGENTS, (
            "GPTBot", "ClaudeBot", "PerplexityBot", "CCBot",
            "OAI-SearchBot", "Claude-User", "Claude-SearchBot",
        ))
        categories = {cf.AI_AGENTS[name][0] for name in cf.DEFAULT_AGENTS}
        self.assertEqual(categories, {"training", "search", "agent"})

    def test_a_training_crawler_refused_at_the_edge_is_reported(self):
        """The convivial-agents.work case: GPTBot gets 403 on all three files."""
        server = FakeServer(SITE_FILES, refuse={
            "GPTBot": ({"/robots.txt", "/sitemap.xml", "/llms.txt"}, 403, "")})
        report = self._run(server)
        blocked = _by_rule(report, "access.blocked")
        self.assertEqual(len(blocked), 3)
        self.assertTrue(all("GPTBot (training): 403" in f["observed"] for f in blocked))
        self.assertTrue(all("ClaudeBot" not in f["observed"] for f in blocked))
        self.assertEqual(_by_rule(report, "llms.missing"), [])
        self.assertEqual(report["summary"]["blocked_files"], 3)
        self.assertEqual(report["summary"]["total_critical_issues"], 3)

    def test_a_1010_for_the_audit_itself_is_blocked_not_missing(self):
        """Browser Integrity Check refuses the tool's own user-agent on llms.txt."""
        server = FakeServer(SITE_FILES, refuse={
            "website-optimizer": ({"/llms.txt"}, 403, "(Cloudflare 1010, Browser Integrity Check)")})
        report = self._run(server, agents=[])
        self.assertEqual(_by_rule(report, "llms.missing"), [])
        blocked = _by_rule(report, "access.blocked")
        self.assertEqual([f["subject"] for f in blocked], ["llms.txt"])
        self.assertIn("1010", blocked[0]["observed"])
        self.assertFalse(report["summary"]["llms_found"])

    def test_a_refused_sitemap_is_found_through_the_robots_directive(self):
        """The sitemap the crawlers are asked for is the one the site names."""
        server = FakeServer(SITE_FILES, refuse={
            "website-optimizer": ({"/sitemap.xml"}, 402, ""),
            "CCBot": ({"/sitemap.xml"}, 402, "")})
        report = self._run(server, agents=["CCBot"])
        self.assertEqual(_by_rule(report, "sitemap.missing"), [])
        blocked = _by_rule(report, "access.blocked")
        self.assertEqual([f["subject"] for f in blocked],
                         ["https://example.com/sitemap.xml"])
        self.assertIn("website-optimizer (audit): 402", blocked[0]["observed"])
        self.assertIn("CCBot (training): 402", blocked[0]["observed"])

    def test_a_refused_unrelated_candidate_does_not_hide_a_missing_sitemap(self):
        """A WAF rule on /wp-sitemap.xml is not a sitemap the site ever named."""
        files = {"/robots.txt": NO_SITEMAP_ROBOTS,
                 "/llms.txt": SITE_FILES["/llms.txt"]}
        server = FakeServer(files, refuse={
            "website-optimizer": ({"/wp-sitemap.xml"}, 403, ""),
            "GPTBot": ({"/wp-sitemap.xml"}, 403, "")})
        report = self._run(server)
        self.assertEqual(len(_by_rule(report, "sitemap.missing")), 1)
        self.assertEqual(_by_rule(report, "access.blocked"), [])

    def test_the_conventional_sitemap_is_probed_without_a_directive(self):
        """No Sitemap: line and nothing readable: /sitemap.xml is the candidate."""
        files = {"/robots.txt": NO_SITEMAP_ROBOTS,
                 "/llms.txt": SITE_FILES["/llms.txt"]}
        server = FakeServer(files, refuse={
            "website-optimizer": ({"/sitemap.xml"}, 403, ""),
            "GPTBot": ({"/sitemap.xml"}, 403, "")})
        report = self._run(server)
        self.assertEqual(_by_rule(report, "sitemap.missing"), [])
        blocked = _by_rule(report, "access.blocked")
        self.assertEqual([f["subject"] for f in blocked],
                         ["https://example.com/sitemap.xml"])
        self.assertIn("website-optimizer (audit): 403", blocked[0]["observed"])

    def test_the_declared_sitemap_is_probed_when_a_fallback_is_read(self):
        """The fallback is coverage; the refusal still belongs to the named URL."""
        robots = ("User-agent: *\nAllow: /\n"
                  "Sitemap: https://example.com/custom-sitemap.xml\n")
        files = {"/robots.txt": robots,
                 "/sitemap.xml": SITE_FILES["/sitemap.xml"],
                 "/llms.txt": SITE_FILES["/llms.txt"]}
        server = FakeServer(files, refuse={
            "website-optimizer": ({"/custom-sitemap.xml"}, 403, ""),
            "GPTBot": ({"/custom-sitemap.xml"}, 403, "")})
        report = self._run(server)
        self.assertTrue(report["summary"]["sitemap_found"])
        self.assertEqual(_by_rule(report, "sitemap.missing"), [])
        blocked = _by_rule(report, "access.blocked")
        self.assertEqual([f["subject"] for f in blocked],
                         ["https://example.com/custom-sitemap.xml"])
        self.assertIn("website-optimizer (audit): 403", blocked[0]["observed"])
        self.assertIn("GPTBot (training): 403", blocked[0]["observed"])

    def test_a_404_for_everyone_stays_missing(self):
        files = {k: v for k, v in SITE_FILES.items() if k != "/llms.txt"}
        report = self._run(FakeServer(files))
        self.assertEqual(len(_by_rule(report, "llms.missing")), 1)
        self.assertEqual(_by_rule(report, "access.blocked"), [])

    def test_a_live_run_reads_content_signal(self):
        files = dict(SITE_FILES)
        files["/robots.txt"] = GOOD_ROBOTS.replace(
            "User-agent: *", "User-agent: *\nContent-Signal: ai-train=yes", 1)
        report = self._run(FakeServer(files))
        findings = _by_rule(report, "robots.content_signal_conflict")
        self.assertEqual(len(findings), 1)
        self.assertIn("*: ai-train=yes", findings[0]["observed"])

    def test_a_configured_name_and_override_are_sent(self):
        server = FakeServer(SITE_FILES)
        config = _live_config()
        config.crawler_files = {"agents": ["GPTBot", "ExampleBot"],
                                "user_agents": {"GPTBot": "GPTBot/9.9"}}
        with mock.patch.object(cf, "_request", server):
            report = cf.run(config, live=True)
        sent = {ua for _p, ua in server.calls}
        self.assertIn("GPTBot/9.9", sent)
        self.assertIn("Mozilla/5.0 (compatible; ExampleBot)", sent)
        self.assertEqual(report["summary"]["agents_probed"], 2)

    def test_the_live_report_conforms_to_its_schema(self):
        server = FakeServer(SITE_FILES, refuse={"GPTBot": ({"/llms.txt"}, 403, "")})
        report = self._run(server)
        self.assertEqual(report["crawl_mode"], "live")
        self.assertEqual(jsonschema.validate(report, jsonschema.load_schema(SCHEMA)), [])


class RequestTest(unittest.TestCase):
    """`_request` keeps a refusal apart from an absence, and reads Cloudflare's code."""

    def _http_error(self, status, body):
        import io
        import urllib.error
        return urllib.error.HTTPError("https://example.com/llms.txt", status, "x",
                                      {}, io.BytesIO(body.encode()))

    def test_a_1010_is_a_403_with_its_code(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=self._http_error(403, "error code: 1010")):
            status, body, detail = cf._request("https://example.com/llms.txt", "x")
        self.assertEqual((status, body), (403, None))
        self.assertIn("1010", detail)

    def test_no_answer_has_no_status(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("refused")):
            self.assertEqual(cf._request("https://example.com/", "x"), (None, None, ""))


class OwnFetcherTest(unittest.TestCase):
    def test_a_candidate_is_requested_once_per_run(self):
        server = FakeServer(SITE_FILES)
        with mock.patch.object(cf, "_request", server):
            fetch = cf._OwnFetcher()
            fetch("https://example.com/robots.txt")
            fetch("https://example.com/robots.txt")
        self.assertEqual([p for p, _ua in server.calls].count("/robots.txt"), 1)


class ConfigTest(unittest.TestCase):
    def test_agents_default_to_the_capability_set(self):
        from wo.config import _crawler_files_settings
        self.assertIsNone(_crawler_files_settings({})["agents"])
        self.assertEqual([a[0] for a in cf.resolve_agents(_crawler_files_settings({}))],
                         list(cf.DEFAULT_AGENTS))

    def test_a_malformed_agent_list_is_refused(self):
        from wo.config import _crawler_files_settings
        from wo.errors import ConfigError
        with self.assertRaises(ConfigError):
            _crawler_files_settings({"crawler_files": {"agents": "GPTBot"}})

    def test_a_malformed_user_agents_map_is_refused(self):
        from wo.config import _crawler_files_settings
        from wo.errors import ConfigError
        with self.assertRaises(ConfigError):
            _crawler_files_settings({"crawler_files": {"user_agents": {"GPTBot": ""}}})

    def test_a_non_table_is_refused(self):
        from wo.config import _crawler_files_settings
        from wo.errors import ConfigError
        with self.assertRaises(ConfigError):
            _crawler_files_settings({"crawler_files": "GPTBot"})


class ContractTest(unittest.TestCase):
    def test_checks_covers_every_rule_this_capability_can_emit(self):
        emitted = set()
        emitted |= set(_ids(cf.audit_sources(robots=None, sitemap=None, llms=None)))
        emitted |= set(_ids(cf.audit_sources(
            robots="User-agent: *\nDisallow: /\nDisallow: /css/\n",
            sitemap="<html>nope</html>", llms="# Title\n")))
        emitted |= set(_ids(cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=EMPTY_URLSET, llms=None)))
        emitted |= set(_ids(cf.audit_sources(
            robots="User-agent: *\nContent-Signal: ai-train=yes\n",
            sitemap=None, llms=None)))
        emitted |= set(_ids(cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=_urlset("https://example.com/gone/"), llms=None,
            pages=[Page(source="b/index.html")], served=set(), host="example.com")))
        emitted |= set(_ids(cf.audit_sources(
            robots=GOOD_ROBOTS, sitemap=None, llms=None,
            access={"robots.txt": [_refusal("GPTBot")], "sitemap": [], "llms.txt": []})))
        self.assertEqual(emitted - set(cf.CHECKS), set())
        self.assertEqual(set(cf.CHECKS) - emitted, set())

    def test_the_two_build_only_rules_drop_out_of_a_live_run(self):
        self.assertIn("sitemap.absent_page", cf.STATIC_ONLY)
        self.assertNotIn("sitemap.absent_page", cf.checks_for(False, probed=True))
        self.assertEqual(set(cf.checks_for(True, probed=True)), set(cf.CHECKS))

    def test_the_access_rule_drops_out_of_a_static_run(self):
        """A file in a build cannot refuse anyone; a static run must not claim it checked."""
        self.assertIn("access.blocked", cf.LIVE_ONLY)
        self.assertNotIn("access.blocked", cf.checks_for(True))
        self.assertIn("access.blocked", cf.checks_for(False, probed=True))

    def test_a_rule_never_runs_without_being_declared(self):
        """`rules_run` and the gate come from one predicate, not two.

        Review found the first version deriving `rules_run` from a static list
        while the rules were gated independently — agreeing only because `run()`
        happens to pass both by the same branch. This asserts the declaration and
        the behaviour from one call each.
        """
        no_build = cf.audit_sources(robots=GOOD_ROBOTS, sitemap=EMPTY_URLSET, llms=None)
        self.assertEqual(set(no_build["rules_run"]), set(cf.checks_for(False)))
        self.assertNotIn("sitemap.absent_page", no_build["rules_run"])

    def test_the_report_conforms_to_its_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<html lang='de'><h1>x</h1></html>", encoding="utf-8")
            (root / "robots.txt").write_text(GOOD_ROBOTS, encoding="utf-8")
            (root / "sitemap.xml").write_text(_urlset("https://example.com/"), encoding="utf-8")
            config = SiteConfig(
                site_url="https://example.com", domain="example.com",
                static_dir=root, workspace_root=root,
            )
            report = cf.run(config)
        self.assertEqual(report["capability"], "crawler-files")
        self.assertEqual(report["crawl_mode"], "static")
        self.assertEqual(
            jsonschema.validate(report, jsonschema.load_schema(SCHEMA)), [])


if __name__ == "__main__":
    unittest.main()
