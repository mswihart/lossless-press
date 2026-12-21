# Put Lossless Press on Cloudflare (free plan)

One Worker serves the page and stores readers' marks in a D1 database. About ten minutes.

On Windows, see "On Windows" at the end first.

1. Make a free account at dash.cloudflare.com.
2. Install Node.js (nodejs.org, the LTS version).
3. In this folder, run:

       npx wrangler login
       npx wrangler d1 create lossless-press

   Copy the `database_id` it prints into wrangler.toml, in place of `PASTE-THE-ID-FROM-d1-create-HERE`.
4. Create the table:

       npx wrangler d1 execute lossless-press --remote --file worker/schema.sql

5. Set two secrets. For each, paste a long random string when asked (a password manager can make one). Keep EXPORT_TOKEN somewhere safe; don't send it to anyone.

       npx wrangler secret put SALT
       npx wrangler secret put EXPORT_TOKEN

6. Build and publish:

       python3 fetch.py && python3 build.py
       npx wrangler deploy

   It prints the address, ending in workers.dev. Readers' marks now go to /api/vote.

## Each rebuild

Set these before `fetch.py`, so it downloads the marks into votes.json and build.py uses them:

    export LP_VOTES_URL=https://<your address>/api/votes
    export LP_EXPORT_TOKEN=<the EXPORT_TOKEN>

The tagger runs on Cloudflare's free AI allowance. In the dashboard, under AI > Workers AI, create a Workers AI API token, and copy your account ID (on the dashboard's home page). Keep the token to yourself, like EXPORT_TOKEN. Then also set:

    export CF_ACCOUNT_ID=<your account ID>
    export CF_API_TOKEN=<the Workers AI token>

Without these the tagger skips itself and the page builds as before.
    python3 fetch.py && python3 tagger.py && python3 build.py && npx wrangler deploy

## Every two hours, automatically

The Rebuild workflow (.github/workflows/rebuild.yml) runs these steps on GitHub Actions and commits what the site learned back to the repository. The Worker starts it: wrangler.toml's `[triggers]` cron calls `scheduled()` in worker/index.js, which asks GitHub to run the workflow. For that:

1. Make a GitHub fine-grained token for your copy of the repository with only "Actions: Read and write", and save it on the Worker:

       npx wrangler secret put GH_DISPATCH_TOKEN

2. In the repository's Settings > Secrets and variables > Actions, add `CLOUDFLARE_API_TOKEN` (for `wrangler deploy`), `LP_EXPORT_TOKEN` and `CF_API_TOKEN`.
3. Change the account ID, site address and repository name in rebuild.yml and worker/index.js to yours.

## What the endpoint guards

- Only the page's own origin can post; bodies over 200 bytes, unknown story ids and other values are refused.
- A reader is a keyed hash of their IP address (SALT), so one mark per reader per story and no IPs stored.
- At most 2,000 marks per reader in 90 days; marks older than 90 days are deleted.
- Only a request carrying EXPORT_TOKEN can read the marks.

## On Windows

1. Install Python 3 from python.org. On the installer's first screen, tick "Add python.exe to PATH".
2. Install Node.js (the LTS version) from nodejs.org.
3. Download this repository (the green Code button, then Download ZIP) and unzip it, open the lossless-press folder, right-click an empty spot and choose "Open in Terminal".
4. Run the steps above with two changes:
   - Type `python` where the steps say `python3`.
   - Run each command on its own line instead of joining them with `&&`.
5. To set a value in that window, use `$env:NAME="value"` instead of `export NAME=value`, for example:

       $env:CF_ACCOUNT_ID="<your account ID>"

   These last until you close the window. A rebuild on Windows, with the vote and tagger values set first:

       $env:LP_VOTES_URL="https://<your address>/api/votes"
       $env:LP_EXPORT_TOKEN="<the EXPORT_TOKEN>"
       $env:CF_ACCOUNT_ID="<your account ID>"
       $env:CF_API_TOKEN="<the Workers AI token>"
       python fetch.py
       python tagger.py
       python build.py
       npx wrangler deploy
6. Edit wrangler.toml with Notepad (right-click, Open with, Notepad).
