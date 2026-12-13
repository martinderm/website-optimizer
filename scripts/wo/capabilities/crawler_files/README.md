# `crawler-files` capability

The documents a site publishes about itself: `robots.txt`, the XML sitemap, and
`llms.txt`. Three files nobody reads until something has been wrong for months.

## Interface

```
python scripts/wo.py crawler-files [--config FILE] [--strict] [--run ID] [--dry-run] [--json]
python scripts/wo.py crawler-files --live        # fetch and probe the three at the site
```

Add `"crawler-files"` to `[audit] capabilities` in `site.optimizer.toml`.

## Rules

| rule_id | Severity | Fires when |
|---|---|---|
| `robots.missing` | warning | no `robots.txt` |
| `robots.blocks_site` | critical | `Disallow: /` under `User-agent: *` |
| `robots.blocks_asset` | warning | a `Disallow` rule cuts off CSS, JS, images, fonts or uploads |
| `robots.sitemap_missing` | warning | `robots.txt` names no sitemap |
| `robots.content_signal_conflict` | warning | a declared `Content-Signal` contradicts the site policy (`search=yes`, `ai-train=no`) |
| `sitemap.missing` | warning | no sitemap was found |
| `sitemap.unreadable` | critical | something answered, and it was not a sitemap |
| `sitemap.empty` | critical | a sitemap that parses and lists nothing |
| `sitemap.absent_page` | warning | **build only** — a built page appears in no sitemap |
| `sitemap.unsupported_url` | critical | **build only** — the sitemap lists a URL the build does not serve |
| `llms.missing` | warning | no `llms.txt` |
| `llms.empty` | warning | `llms.txt` contains no links |
| `access.blocked` | critical | **live only** — a file answered 401/402/403 to the audit or a probed crawler |

## Two sources, one set of rules

In static mode the three are files in the build output; with `--live` they are
three URLs. Nothing above the resolver can tell the difference — the same
arrangement `pages` gives the page-reading capabilities (D33), applied to
documents instead of pages.

**Unlike `links`, this capability does not refuse a crawl.** A `Disallow: /` is
worth finding on any site, including one with no build output at all, so a live
run reports less rather than nothing: the two build-only rules leave `rules_run`,
which is how a reader can tell they were skipped instead of passing.

The live path fetches the three documents, following a sitemap index to its
children. It renders no pages and needs no browser.

**A live run also asks who may read them.** `robots.txt` and `llms.txt` are
requested once as the audit's own user-agent and once per configured AI crawler
(default: `GPTBot`, `ClaudeBot`, `PerplexityBot`, `CCBot`, `OAI-SearchBot`,
`Claude-User`, `Claude-SearchBot`). The sitemap is requested under every
`Sitemap:` URL the site names and under the one the audit actually read; if the
site names none and none was read, the conventional `/sitemap.xml` is the probe
target. Each finding names the URL. A 401, 402 or 403 is `access.blocked`, not
`*.missing`: the file may be there, and a missing finding would send the reader
to the build while the edge is the cause. Where the body names a Cloudflare
error code, the finding carries it; 1010 is Browser Integrity Check.

```toml
[crawler_files]
agents = ["GPTBot", "Claude-User"]          # omit for the default set
[crawler_files.user_agents]
GPTBot = "GPTBot/9.9"                       # only if an operator changed it
```

Only refusals are kept. A 404 to the audit's own request is still `*.missing`;
a 404 or 200 seen only by a probed crawler does not change what the audit could
read. A non-404 own failure — timeout, TLS error, 5xx, 429 — is also still
reported as `*.missing` today: there is no separate "could not read" rule yet.
A timeout says nothing about policy, so treat that finding as "not verified",
not as proof of absence. The probe shows how the edge treats the user-agent
string; it does not use a crawler operator's verified IPs, and it cannot prove a
dashboard setting.

## Content-Signal

`robots.txt` can declare `Content-Signal: search=yes, ai-train=no`, the
mechanical half of the default policy in `references/llm-visibility.md`. The
audit compares a declared value with that policy and reports a contradiction as
`robots.content_signal_conflict`. `search=no` denies the indexing the site is
trying to earn; `ai-train=yes` grants the training use the policy refuses.

A missing declaration is **not** a finding: the Content Signals text says a
signal the operator does not include neither grants nor restricts permission.
A declaration under `User-agent: *` is the site default; one under a named
crawler is evaluated for that crawler and can reverse the default on its own.

## No coverage claim from a sitemap that could not be read *in full*

This is the one rule interaction worth knowing about. If the sitemap is missing,
unreadable, empty - **or an index whose children only partly loaded** - the two
coverage rules are skipped entirely, because the alternative is a sitemap that
fails to parse making every page on the site look absent from it: the loudest
wrong answer available here, arriving as a hundred warnings.

The partial case is the harder one, because the child that *did* load looks like a
complete sitemap. It was found by an independent review of this file rather than
by a test; the test was written with the fix, and it fails without it.

`checked_pages: 0` in the summary is therefore not "no pages" but "no coverage was
claimed" - and where coverage *was* claimed it counts the pages actually compared,
so the 404 page and any `noindex` page are not in it.

## What it does not check

- **Whether the sitemap is *complete* in intent.** A page can legitimately be
  absent: it may be `noindex`, or not meant to be indexed. The 404 page and any
  page carrying `noindex` are exempt from `sitemap.absent_page`; every other
  absence is raised as a question, not a verdict.
- **Whether the pages in the sitemap are the *right* pages.** `lastmod` accuracy,
  `changefreq` and `priority` are not read. Google ignores the last two, and the
  first is only as good as the generator.
- **Whether a crawler obeys `robots.txt`.** The live probe says what the server
  answered a user-agent, not what the crawler did later.
- **Whether a block is a Cloudflare dashboard setting.** A fetch from this
  machine uses the user-agent string, not the operator's verified IPs, and the
  response does not name the rule. Confirm the policy in AI Crawl Control /
  Security Events; `references/llm-visibility.md` names the settings that
  produce a 403.
- **Anything about indexing itself.** `indexing.md` also covers Search Console,
  the URL-prefix rule and Bing Webmaster Tools; those need a console, not a
  fetch, and the reference says so next to the rules this capability does check.
- **Blocked *paths* that are content.** `robots.blocks_asset` knows the usual
  delivery prefixes. A site blocking `/werke/` is telling crawlers something, and
  only a person can say whether it meant to.
