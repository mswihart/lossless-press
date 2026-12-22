# Lossless Press

A calm news front page: four sections of ten headlines, each linking out to the outlet that wrote it, rebuilt every two hours from hundreds of RSS feeds. Claude, following the public brief in [editor.md](editor.md), picks the main story, the order and the clearest of the outlets' own headlines. Readers tap the small wave beside a headline to mark it signal or noise, and those marks help decide which stories are considered.

**Live site:** https://press.lossless-news.workers.dev

Everything is Python's standard library, one small script on the page, and one Cloudflare Worker. It runs on free plans (GitHub Actions, Cloudflare Workers, D1 and Workers AI).

## How a rebuild works

Every two hours the Worker's timer starts the **Rebuild** workflow, which runs:

    python3 fetch.py    # pull every feed in sources.json, plus readers' marks -> items.json, votes.json
    python3 embed.py    # optional: meaning fingerprints, so articles about the same event group together
    python3 tagger.py   # optional: a small model labels each new story -> tags.json, vocab.json
    python3 build.py    # group, rank and lay out the page -> site/index.html
    npx wrangler deploy # publish the page and the Worker

It then commits what the site learned (attrs.json, tags.json, vocab.json, votes.json, review.json) back to `main` for the next run. The steps marked optional need a Workers AI token; without one the page falls back to matching headline words and builds as before.

## Files

| File | What it does |
|---|---|
| `fetch.py` | Downloads every feed in `sources.json` and, on the real site, readers' marks. |
| `embed.py` | Turns each headline into an embedding so `build.py` can group by meaning. |
| `tagger.py` | Gives each new story a value in eight attributes (topic, tone, basis, stakes, newness, focus, style, depth) and up to three free tags. Tags that recur and that marks lean on are promoted; ones that predict nothing are retired. |
| `learn.py` | Turns readers' marks into weights on story attributes and gives each story a chance of being signal. |
| `review.py` | The editor's last look: a model can merge two headlines about the same event or move one to the right section. It never rewrites anything. Changes are logged in `review.json`. |
| `build.py` | Groups articles into stories, ranks them and writes the page. |
| `trial.py`, `editor.md`, `trial/` | The front page editor's desk: after each rebuild `trial.py` saves the likeliest stories, a scheduled Claude task judges them by the brief in `editor.md`, and the checked answers go to the branch `claude/front-page-editor`. |
| `pairs.py`, `desk.html` | The publisher's private desk: after each editor run, 15 pairs of stories, tap the one that matters more. The answers go into the editor's brief and measure how often its scores agree; one in five is kept out of this repository as an exam. |
| `memory.py`, `taste.md` | What the editor remembers and learns: the publisher's rulings (`taste.md`), its calls of the last two weeks, and a short list of lessons that stay only if later days bear them out. |
| `rising.py` | Spots stories that outlets are picking up quickly, from the publish times in their feeds. They are marked "rising". |
| `picks.py` | Applies those answers to the live page: main story, order, sections and headlines. |
| `worker/` | The Cloudflare Worker: serves the page and stores marks in a D1 database (`schema.sql`). |
| `sources.json` | The source list and each source's home section. Signal sources only help rank; `never` lists outlets that are never shown. |
| `attrs.json`, `tags.json`, `vocab.json`, `votes.json`, `review.json` | State the rebuild saves between runs. |
| `rebuild.cmd` | Double-click on Windows to start a rebuild now. |

Workflows in `.github/workflows/`: **Rebuild** (the live site), **Lab** (fetch today's stories as a download for tuning; publishes nothing) and **Tag sample** (try the tagger on a few headlines; saves nothing).

## How ranking works

- When the editor's picks are under 14 hours old, they set the main story, the order in each section and which outlet's headline is shown. Stories that broke since get a few places, and a very widely carried one can take the main spot. Setting the repository variable `LP_EDITOR` to `off`, or a missed editor run, brings back the ranking below.
- Each section shows its ten stories with the highest chance of being signal. The banner is the top story overall; before anyone marks anything, that is the most widely carried recent story.
- A story is "rising" when at least three outlets first published on it in the last three hours, and more than in the three before. It gets a mark and a small nudge in the editor's order, enough to settle a close call. How much coverage a story has still doesn't decide whether it matters.
- `learn.py` fits weights on each story's attributes (outlet, section, reach, headline shape, words, tagger labels) to readers' marks. It starts from a stated lean toward calm, factual, in-depth reporting, and readers' marks pull it away from that the more they agree.
- The line under the masthead shows the cycle's signal percent. Tapping it opens a breakdown of what moved it since the last update, by category (the last cycle's figures are kept in cycle.json).
- A story links to a version readers can open: straight from the outlet and not paywalled (the `paywall` list in `sources.json`), when that outlet's headline says about the same.
- A headline's own words can move it to another section (`KEYWORDS` in `build.py`).

**Guards against brigading:** one mark per reader per story; each reader counts once per attribute; marks fade with a 30-day half-life; and weights start from an even prior, so several readers must agree before anything moves.

## Privacy and security

- A reader is a keyed hash of their IP address, so no IPs are stored, and marks older than 90 days are deleted.
- The page is static HTML with a strict Content Security Policy (the one script is allowed by its hash), no referrer, and every link escaped and limited to http(s).
- Visit counts use Cloudflare Web Analytics, which sets no cookies.

## Run your own

See [DEPLOY.md](DEPLOY.md) to put a copy on Cloudflare's free plan.

To publish only chosen stories, list their ids (`data-id` on each link) in `approvals.txt`, one per line, with the banner marked by a leading `*`.

## License

MIT. See [LICENSE](LICENSE).
