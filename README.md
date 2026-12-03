# Lossless Press

Static news page in four sections, rebuilt every two hours. Python standard library only, plus one small script on the page.

    python3 fetch.py    # pull every feed in sources.json -> items.json
    python3 tagger.py   # optional: a free Cloudflare model tags each story; the tag list evolves -> tags.json, vocab.json
    python3 build.py    # group, sort, score -> site/index.html

- sources.json: the source list (mirrors the Wire Desk Sources sheet) and each source's home section. Signal sources only help rank. "never": outlets never shown, by site or by name.
- A headline's own words can move it to another section (KEYWORDS in build.py). The banner is the story with the highest signal rating; before any marks, that is the most widely carried recent story.
- No curator. Readers mark headlines signal or noise; learn.py turns everyone's marks into weights on story attributes (outlet, section, reach, headline shape, words, tagger terms) and gives each story a chance of being signal (the average weight of its attributes). Each section shows its ten highest, and the line under the masthead shows the cycle's signal percent: the average of every story's chance. With no marks it reads 50%; the order then favors widely carried, recent news.
- Guards against brigading: one mark per reader per story; each reader counts once per attribute (net, clipped to ±1); marks fade with a 30-day half-life; weights start from an even prior so several readers must agree.
- Where marks live: the reader's browser, plus, on the real site, the vote endpoint (worker/index.js on Cloudflare with D1; setup in DEPLOY.md), which fetch.py downloads into votes.json when LP_VOTES_URL and LP_EXPORT_TOKEN are set. On the claude.ai preview they go to the page's shared store instead (one record per reader; only Contributor access or above can write).
- attrs.json keeps each shown story's attributes for 90 days so older marks still count.
- tagger.py: a small model on Cloudflare Workers AI (free daily allowance) gives each new story one value in eight attributes (topic, tone, basis, stakes, newness, focus, style, depth) and up to three free tags. Free tags start as candidates; once a day near-duplicates merge, candidates that recur and that marks lean on are promoted, and terms with plenty of marks that predict nothing are retired (vocab.json). Only active terms count toward scores. Needs CF_ACCOUNT_ID and CF_API_TOKEN (setup in DEPLOY.md); without them the page uses its own attributes. A batch the model can't label waits for the next run.
- approvals.txt: if it lists headline ids (data-id on each link), one per line, banner marked with a leading *, only those publish.
- Readers: each story has a small live wave beside it, clean when readers rate it signal and static when they rate it noise. Tapping it marks the story signal, then noise, then clears. Long-press a headline (right-click, or "m" when focused) and it turns over like a card: Signal / Noise / Share / Back and the other outlets carrying it.
- Security: static HTML, strict CSP with the script allowed by its hash (computed at build), no-referrer, every link escaped and limited to http(s). Shared-store rules let each reader write only their own record.
