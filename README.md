# molt

**English** · [简体中文](README.zh-CN.md)

molt is a self-hosted feed you manage from one command bar. Ask it to watch a page, publish a draft, or move the command bar itself. Visitors see only the posts you publish. If a layout change makes the bar hard to reach, open [the recovery page](#recovery).

Built for one administrator and a single server process. Python 3.9+, SQLite, and plain HTML, CSS and JavaScript. No build step or third-party Python packages required.

## Quick start

On macOS or Linux, use a maintained Python release with `sqlite3`, `ssl`, and system CA certificates.

```sh
git clone https://github.com/Drigrow/molt-shell.git
cd molt-shell
./setup.sh
./run.sh
```

Setup creates two passwords in `.env` and preserves the file on subsequent runs. Open it locally to find your credentials. The server listens on `127.0.0.1:8787` by default and uses HTTP Basic authentication.

| Page | Username | Password |
| --- | --- | --- |
| [Admin](http://127.0.0.1:8787/) | `admin` | `MOLT_PASSWORD` |
| [Public feed](http://127.0.0.1:8787/board) | None | None |
| [Recovery](http://127.0.0.1:8787/shell) | `shell` | `MOLT_RESCUE` |

The interface follows your browser's preferred language. Chinese locales get Chinese, all others get English. Append `?lang=en` or `?lang=zh` to any page to override it for that visit. Posts, job names, and custom prompts stay as written.

Press **⌘ K** or **Ctrl K** to focus the bar. Paste a multiline draft or use **Shift+Enter** for a line break. **Enter** sends the command. **Esc** dismisses the reply. Stop the server with **Ctrl C**.

## Local commands

No API key needed. Try `post Hello|Welcome to molt` and open the public feed in another tab. It refreshes every five seconds.

Enter one command at a time. Both English and [Chinese](README.zh-CN.md) commands work in either interface. Use a vertical bar to separate fields where shown.

| Goal | Command |
| --- | --- |
| Move and resize the bar | `bar top-right width 420 radius 16 size 16` |
| Change the layout | `dark grid 3` or `light list` |
| Restore the default layout | `reset` |
| Save a draft | `draft Log\|First version` |
| Replace the whole body | `edit Log\|Second version` |
| Replace paragraph 2 | `paragraph Log\|2\|New second paragraph.` |
| Rename a post | `rename Log\|Flight notes` |
| Publish or withdraw it | `publish Log` or `unpublish Log` |
| Pin or unpin it | `pin Log` or `unpin Log` |
| Watch a page every 30 minutes | `watch Example https://example.org 30` |
| Change the schedule to 08:15 daily | `schedule Example\|15 8 * * *` |
| Pause or resume a job | `pause Example` or `resume Example` |
| Undo the last change | `undo` |

A watched page produces a post with the same name as its job. Use `delete-job Example` to stop watching and keep the post. Use `delete-post Example` to remove the post and disable automatic publication. Future changes become drafts. For duplicate names, use the ID shown on the admin page, for example `delete #a1b2c3d4e5`.

Deletion, script activation and automatic publishing require confirmation. So do model proposals to publish a new post or draft, or replace an existing body in full. Type the displayed command, such as `confirm abc123`, within 120 seconds. A restart, state change or new confirmation request invalidates the code. Confirmation applies to the entire batch.

**Undo** restores the state before the last agent change, including reverting subsequent scheduler updates. It pauses every job. Use recovery for older snapshots.

### Keep editing the same post

Paste this as one command, including the line breaks.

```text
draft Crossing|The ferry left at dawn.

Rain fell all morning.

We arrived at noon.
```

The edited card now shows `@` in this admin tab. Send the following commands one at a time.

```text
paragraph @|2|The rain stopped at ten.
rename @|Morning crossing
publish @
undo
```

The first and last paragraphs stay intact. Undo returns the renamed post to drafts. The tab keeps only the changed post's ID and site revision. A reload, another site change (including a job update), or a successful command that doesn't change exactly one post clears the reference. Use the title or the `#ID` on the admin card to resume.

With a model connected, substitute `revise @|2|Make it more concise` for the first edit. Only the selected paragraph and your instruction go into this model request. It cannot rename, publish or run other actions. Each nonblank line counts as one paragraph, starting at 1. Blank lines and the rest of the post stay intact.

Structured draft, edit, paragraph, rename and publish commands stay local even with a model connected. `publish Log` publishes the existing post. Use `post Log|Body` to create a new public post. With duplicate titles, use `#ID` or the marked `@` target.

Start a free-form command with `@` and a space, for example `@ Rename this post to Morning crossing`, to restrict the model to the marked article. It receives only your command and that post's metadata. To edit the site and posts together, omit the prefix.

For free-form edits, put the exact title in double quotes or separate it from surrounding words with spaces. For example, ask “Move the bar to the left and replace paragraph 2 of Log with ‘The ferry arrived at noon.’” The model gets paragraph counts. For multiple posts or ambiguous titles, give each target's `#ID`. An invalid action cancels the entire batch, including layout changes.

## Connect a model

Run `./setup.sh` in a terminal and choose OpenAI, Claude, Gemini, Grok, OpenRouter or OpenAI-compatible. Press Enter to keep the current settings (local mode on a new install). For unattended installs use `./setup.sh --non-interactive`.

1. For a custom endpoint, enter the full base URL including its version prefix. Use HTTPS or HTTP on loopback. Give each endpoint a distinct profile name. You can reuse a name only for the same URL.
2. Enter your API key at the hidden prompt. The wizard requests `/models` and follows up to 20 pages using `after_id` or `pageToken`. Filter by substring, then select a number. If discovery fails or returns no models, enter an ID manually. With the same URL and key, this keeps previously cached IDs.
3. Confirm a short, potentially billable Chat Completions probe. Successful probes save the selection. Run setup again to add another provider or refresh its list.

The admin command bar handles these commands locally, even if the current model is offline:

- `models` shows the active model and cached IDs.
- `switch to provider:model-id` selects a configured model. You can use just the ID or a unique part of it. If two profiles share an ID, the bar suggests qualified names without sending a probe. For example, enter `switch to work:shared` to pick `shared` from the `work` profile. A switch sends one short probe to the target. Failure keeps the old selection. Future requests and summaries use the new provider.
- `switch to local` disables model calls. Jobs requiring summaries need a working model.

Admin API: use HTTP Basic with `GET /models` to list IDs or `POST /models` with `X-Molt: 1` and JSON `{"model":"provider:model-id"}` to switch. Never send API keys through the bar. The wizard stores credentials in plaintext in `data/providers.json` (mode 0600, excluded from Git). Protect this file and back it up separately from the database. Profile changes are independent of site snapshots.

If the profile file is unreadable or invalid, the admin page shows **Local · Check setup**. Local commands and recovery still work. Model calls stop, including calls to the `env` profile. Both `/models` methods return HTTP 503 and setup leaves the file untouched. Back up the file privately and repair it, or move it aside and run `./setup.sh` again. Moving it aside re-enables any model configured in `.env`. The server reads profiles on each request.

**Manual configuration** remains available as the `env` profile. Wizard selections take precedence. When `env` is selected, restarting picks up changes to `MOLT_MODEL`. Removing `MOLT_API` returns that profile to local mode. Use a provider that supports `/chat/completions`. The startup script sources `.env` in a POSIX shell. Use trusted values, quote them with single quotes, and keep the file out of Git.

```sh
MOLT_API='https://your-provider.example/v1'
MOLT_MODEL='your-model'
MOLT_KEY='your-api-key'
```

Try asking:

- Move the bar to the bottom right. Make it navy, 460 pixels wide, and use two columns on an ivory background.
- Check https://example.org every 20 minutes. Summarize changes in two sentences and save them as drafts.
- Run the Example job at 8 am daily and publish future updates automatically.

The model handles ordinary requests independently, without chat history. Reset, undo and confirmation stay local. The server validates every action before saving the batch. You can change colors, fonts, spacing, radii, the site name, list or grid layout (1–4 columns), and the bar's position, width, text size and placeholder. Narrow screens use one column. The agent cannot inject HTML, CSS or JavaScript or edit source files.

**Data sent to the provider** for free-form management includes your command, theme, job settings and URLs, script aliases, post titles and metadata. Existing post bodies are excluded. Paragraph revisions and summaries use separate requests without tools, with the selected paragraph or changed source material respectively. Keep secrets out of commands, URLs and titles. Review sources before enabling automatic publication.

## Scheduling in plain language

With a model connected, describe when a job should run. The agent translates calendar rules into five-field cron using server local time. For example, “Check https://example.org every Monday, Wednesday and Friday at 8:30 am” maps to `30 8 * * 1,3,5`. “Check every 72 hours” becomes a fixed interval of 4,320 minutes, so month boundaries do not reset the cadence. Check the resulting schedule on the admin page. One-off and sub-minute schedules are unsupported.

## Sources and scheduled jobs

Search uses [Exa](https://exa.ai/docs/admin/billing) Lite first. Set `MOLT_EXA_KEY` in `.env`. For fallback, set `MOLT_SEARCH` to a public SearXNG endpoint with JSON enabled. Existing SearXNG-only setups still work. Restart after changing settings.

The default cap of 2,500 attempts per UTC month estimates $10 at $4 per 1,000 Lite requests. SQLite counts attempts across jobs and restarts, independently of snapshots. Set a lower cap for shared accounts or 0 to disable Exa. This cannot track other apps, pricing changes or paid balances. Use a free-only account or a provider-side key budget to bound spending.

The same query goes to SearXNG when the cap is reached, Exa runs out of credits (402), throttles requests (429), fails or returns no results. A 402 skips Exa for the rest of the UTC month. A 429 respects Retry-After in seconds (default 60). Without a fallback the job reports failure. Script registration is optional.

```sh
MOLT_EXA_KEY='your-exa-key'
MOLT_EXA_MONTHLY_LIMIT=2500
MOLT_SEARCH='https://search.example.org/search'
MOLT_SCRIPTS='{"report":["/opt/molt-tools/report","--daily"]}'
```

Restart and try these local commands:

```text
search Releases|open source database releases|60
script Daily|report|0 8 * * *
watch Example https://example.org 15 8 * * *
```

- **Intervals** accept any positive whole number of minutes. The first run is due at the next check. Pausing, resuming and rescheduling preserve the last run time and source hash. A new interval counts from the last run.
- **Cron** uses server local time and five fields in this order — minute, hour, day of month, month, weekday. Use numbers, wildcards, lists, ranges and steps such as `*/5` or `1-30/5`. Sunday is 0 or 7. Missed minutes are skipped.
- **Calendar rules** require either day field to match when both are restricted. If either starts with an asterisk, both must match. For example, `0 8 */1 * 1` runs only on Mondays at 08:00. Invalid legacy schedules pause automatically. Correct them with `schedule`, then use `resume`.
- **Fetching** accepts public HTTP(S) URLs on ports 80 and 443. It reads up to 512 KiB of static text without running JavaScript. Search keeps the first six titles and URLs. Summaries use up to 10,000 characters. Generated posts display up to 1,800.
- **Updates** replace one post per source, initially a draft by default. Unchanged material preserves edits and publication status. Changed material may overwrite edits. Changing the source, job type or summary instruction resets deduplication. Unpublishing a linked post disables automatic publication.
- **Scripts** run by absolute path with fixed arguments, without shell expansion. Output is discarded. A successful run means exit code zero. Scripts time out after 60 seconds and run without sandboxing. Use a dedicated low-privilege account.

The admin page shows job status and last run time. The limits are 32 jobs and 100 posts.

### System cron

The built-in scheduler runs jobs serially. It wakes on commands, at minute boundaries and when an interval comes due. Slow jobs can delay the next pass. To use system cron instead, set `MOLT_EXTERNAL_CRON=1`, restart, and add this line to the same user's crontab with the actual absolute path:

```cron
* * * * * /opt/molt/run.sh --tick
```

molt never edits the system crontab.

### Fake-IP proxies

By default, fetches reject addresses in `198.18.0.0/15`. Only for a trusted local Fake-IP proxy, set `MOLT_FAKEIP_HOSTS='example.org,www.example.org'` and restart. The exception requires an exact hostname, HTTPS on port 443 and a valid certificate. Redirects are checked at every hop. Leave this empty on a typical VPS.

## Recovery

[/shell](http://127.0.0.1:8787/shell), [/rescue](http://127.0.0.1:8787/rescue) and [/recovery](http://127.0.0.1:8787/recovery) serve the same independent HTML page. It needs no JavaScript, theme or model and offers no command shell. Use a private window if your browser cached admin credentials.

- **Reset layout** keeps posts and jobs.
- **Pause all jobs** leaves already running processes alone.
- **Restore a snapshot** rolls back the whole site and pauses all jobs. SQLite keeps the latest 50 states and combines consecutive scheduler writes. If a snapshot expires, the page refreshes the list without changing your data.

If `.env` loads but the script registry is malformed, all scripts are disabled and a warning appears in the startup log and recovery page. Previously active jobs resume after you fix the configuration and restart. Pause them first if needed.

Stop the service before backing up `data/molt.sqlite` and `.env`. Store them separately. If the server cannot start or the database is corrupt, restore from the host.

## Deployment

Use plain HTTP only on localhost. For remote administration, forward the port with `ssh -L 8787:127.0.0.1:8787 user@host`. For a public feed, put a reverse proxy with TLS, rate limits and request timeouts in front of molt. Expose only `/board`, `/feed`, `/style.css` and `/app.js`. Keep admin and recovery private. Restrict outbound traffic on the host. There is no tenant isolation.

## Development

```sh
python3 -B -m unittest -v
# Optional frontend checks with Node.js 18+
node --check app.js
node --test test_app.js
```

Tests use temporary databases and a simulated model. They require no paid API or crontab changes. Routes and scheduling live in `server.py`, command parsing and validation in `agent.py`, sources and scripts in `jobs.py`, and snapshots in `store.py`.
