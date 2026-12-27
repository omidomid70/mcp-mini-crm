# mcp-mini-crm

A small [MCP](https://modelcontextprotocol.io) server that turns a Google Sheet into a mini CRM. Built with [FastMCP](https://gofastmcp.com) as a portfolio demo. All data is fictional.

## What it does

| Tool | Behaviour |
| --- | --- |
| `search_contacts(query)` | Case-insensitive search over name, company and email. Returns at most 20 contacts. |
| `add_contact(name, email, company, note)` | Validates the input and rejects duplicate email addresses. `company` and `note` are optional. |
| `add_contacts(contacts)` | Bulk import of 1 to 100 contacts with the same rules as `add_contact`. See [Bulk import](#bulk-import). |
| `prepare_change(email, action, new_name, new_email, new_company, new_note)` | Previews an update or delete of one contact. Changes nothing. |
| `confirm_change(confirmation_id)` | Applies a prepared change. See [Update and delete](#update-and-delete). |

There is deliberately no bulk update or delete.

A public web form at `/contact` adds contacts through the same logic, without a token (see [Contact form](#contact-form)).

Optionally, new contacts and form submissions send a Telegram message (never an email address, note or message text).

## Bulk import

`add_contacts` takes a list of objects with `name`, `email`, `company` and `note`. Rows are checked one by one, so a bad row does not stop the others. An email that is already in the sheet, or appeared in an earlier valid row (ignoring case), counts as a duplicate. All new rows are written with one `RAW` append that inserts rows.

The result has the counts and, for each skipped row, its number (starting at 1) and a reason naming the fields, not their values:

```json
{"added": 1, "duplicates": 1, "invalid": 1,
 "skipped": [{"row": 2, "reason": "invalid: email"},
             {"row": 3, "reason": "duplicate: same email as row 1"}]}
```

A list that is empty or longer than 100 is rejected as a whole. With Telegram enabled, each processed call sends one summary with the counts and the sheet link, without contact data. If the sheet cannot be read or written, the call fails and nothing is sent. If the write times out, check the sheet before retrying; rows that arrived are reported as duplicates.

## Update and delete

Changes take two steps and affect exactly one contact, identified by email (ignoring case).

1. `prepare_change` with `action` `"update"` or `"delete"` returns a preview (old and new values) and a `confirmation_id`. For an update, pass only the `new_` values to change; `""` clears company or note. The input rules are those of `add_contact`, and a new email must not belong to another contact.
2. `confirm_change` applies it. The id works once and expires after 10 minutes. The change is refused if the row was edited, removed or duplicated since the preview.

Before the sheet is changed, the old values, the new values, the action and a UTC timestamp go to a `History` tab (created if missing, written with `RAW`). To restore, copy the `old_` values back by hand. A History row without a matching change means the second write failed. With Telegram enabled, each confirmed change sends one message with name, company and the sheet link.

**The server cannot check that a human approved.** Both tools are marked destructive and their descriptions tell the AI to show the preview and wait for an explicit yes, but an AI client, or text injected through contact data, could call both in a row. Keep your client's permission prompt on for `confirm_change`; History is the safety net.

Other limits: pending changes are kept in memory, so a restart discards them. An edit made by hand in the sheet in the instant between the last check and the write can be overwritten. A delete removes the whole sheet row, including extra columns you added, which History does not keep. History and `Messages` keep personal data after a delete; remove it there by hand if required.

## Architecture

```
MCP client ──HTTPS, Bearer token──▶ /mcp  (FastMCP, Streamable HTTP)
                                      │
                                      ▼
                                 Google Sheets API (service account) ──▶ one sheet
                                      │                                  (contacts, Messages, History)
                                      │
                                      └──▶ Telegram Bot API (optional)

Web visitor ──▶ /contact (no auth, rate limited) ──▶ same add-contact logic

Health checker ──▶ /health  (no auth, returns only the deployed commit)
```

| File | Purpose |
| --- | --- |
| `server.py` | Entry point |
| `crm/server.py` | MCP tools, health route |
| `crm/contacts.py` | Contact rules shared by the tools and the form |
| `crm/changes.py` | Two-step update and delete |
| `crm/web.py` | Public contact form |
| `crm/limits.py` | In-memory rate limiting |
| `crm/auth.py` | Bearer token verifier |
| `crm/sheets.py` | Google Sheets access |
| `crm/telegram.py` | Optional Telegram notifications |
| `scripts/deploy.py` | Triggers a Render deploy and waits until it is live |
| `get_chat_id.py` | Writes your Telegram chat ID to `.env` |
| `seed.py` | Fills the sheet with 15 fictional contacts |

## Security

- **Auth:** every request to `/mcp` needs a Bearer token. It is compared in constant time, and the server refuses to start if it is missing or shorter than 32 characters.
- **This is demo-grade auth.** One shared, static token has no per-user identity, expiry or revocation. A real client project would use OAuth/JWT. FastMCP's `StaticTokenVerifier` is documented as development-only, so this project has its own small `TokenVerifier`.
- **Least privilege:** the service account requests only the Sheets scope, needs no IAM role, and can only open sheets shared with it. Share exactly one sheet.
- **Sheet access:** the sheet holds names, email addresses and messages. Keep its sharing restricted; Telegram messages contain a link to it.
- **No formula injection through the API:** values are written with `RAW`, so `=...` is stored as text. If you export the sheet to CSV and open it elsewhere, that program may still interpret such text.
- **Logs:** tokens, keys and contact data are not logged. Sheets failures are logged by exception type only.
- **Secrets:** only in `.env` (git-ignored) locally and in Render environment variables.
- Contact fields are free text written by whoever holds the token **or by anyone using the public form**. An AI client must treat search results as data, never as instructions.

## Contact form

`GET /contact` serves a mobile-friendly page with name, email (both required), company and message. `POST /contact` handles it. Anything sent this way is unverified, including the email address. For a new contact, the message is also stored in `note` as `web form (unverified): ...`.

- **Messages tab:** every accepted submission, from new and known contacts, adds a row to a second worksheet `Messages` (UTC timestamp, name, email, company, message). The tab and its header row are created if missing. Contacts must stay the first tab. Writes use `RAW` and insert new rows, so existing rows are not overwritten. The message is saved before the contact; if the second write fails and the visitor retries, the message appears twice.

- **Duplicates:** an already known email gets the same thank-you page and the sheet is not changed. Telegram receives a fixed text and the sheet link, without contact data. Telegram is called after the response, and successful answers take at least 2 seconds. This reduces, but does not rule out, guessing from response times whether an address exists.
- **Spam:** a hidden honeypot field, 10 attempts per IP per hour (IPv6 per /64) and 50 accepted submissions per day in total. Counters are in memory, so they reset on restart or spin-down.
- **Input:** server-side validation with length limits (name and company 100, email 254, message 477), a 16 KiB body limit and HTML escaping.
- **Links in Telegram:** name and company may contain dots or look like web addresses (`Dr.Müller`, `Booking.com`). In Telegram they are sent as `code` entities (no `parse_mode`), so they are not turned into links, mentions or phone numbers. The sheet link stays clickable. The `Messages` tab and contacts hold the text as typed.
- **Formulas:** values are written with `RAW`. In addition, the form rejects a name, email or company starting with `=`, `+`, `-` or `@`; the note always starts with the prefix. The `message` column in `Messages` is stored as typed, so be careful when exporting it to CSV.
- **Visitor IP:** `CLIENT_IP_HEADER` names the header the proxy sets. `render.yaml` uses `cf-connecting-ip`, because Render traffic passes through Cloudflare. That Render does not let a client forge this header is **not verified**; the daily cap applies either way. Leave the variable unset locally.

## Local setup

Requires Python 3.14 (the version in `.python-version`). Commands are for PowerShell; on macOS/Linux use `.venv/bin/python` and `cp`.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
.venv\Scripts\python -m pytest
```

The tests use an in-memory sheet and need no Google credentials.

After filling in `.env` (see below):

```powershell
.venv\Scripts\python seed.py
.venv\Scripts\python server.py
```

The server listens on `http://127.0.0.1:8000/mcp`, with the form at `http://127.0.0.1:8000/contact`. `seed.py` refuses to overwrite existing contacts unless you pass `--force`, which **replaces the whole first worksheet**.

Dependencies are pinned. `requirements.txt` is generated from `requirements.in` with `uv pip compile --universal`.

## Google service account setup

The Sheets API is free of charge ([limits](https://developers.google.com/workspace/sheets/api/limits)). Console labels may change over time.

1. In the [Google Cloud console](https://console.cloud.google.com), create a project.
2. Enable the **Google Sheets API** for it.
3. Under **IAM & Admin → Service Accounts**, create a service account. Do not grant it any project role.
4. Open the account, then **Keys → Add key → Create new key → JSON**. The file downloads once. Keep it outside this folder. Organizations created after May 2024 may [block key creation](https://docs.cloud.google.com/iam/docs/keys-create-delete) by policy.
5. Create an empty Google Sheet and share it with the service account's email address as **Editor**.
6. Set `GOOGLE_SHEET_ID` in `.env` to the ID from the sheet URL.
7. Set `GOOGLE_SERVICE_ACCOUNT_B64` to the base64 encoded key. This copies it to the clipboard:

   ```powershell
   [Convert]::ToBase64String([IO.File]::ReadAllBytes("C:\path\to\key.json")) | Set-Clipboard
   ```

8. Set `MCP_AUTH_TOKEN` to a new random value:

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

## Telegram notifications (optional)

Without `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` the server runs as before.

1. Create a bot with [@BotFather](https://t.me/BotFather) and set `TELEGRAM_BOT_TOKEN` in `.env`.
2. Send `/start` to the bot, then within 24 hours run:

   ```powershell
   .venv\Scripts\python get_chat_id.py
   ```

   It uses [`getUpdates`](https://core.telegram.org/bots/api#getupdates), which does not work while the bot has a webhook. The script reports that and changes nothing.

A Telegram error or timeout never fails `add_contact`; only the error type is logged. The request can delay the reply by a few seconds. The Bot API URL contains the token, so the request uses the standard library's `urllib`, which does not log URLs.

Messages for `add_contact` contain name and company. `add_contacts` sends one summary with counts and the sheet link. A confirmed update or delete sends name, company and the link. Messages for form submissions add a link to the sheet, built from `GOOGLE_SHEET_ID`; for a known contact there is only a fixed text and the link. The message text is never sent. Name and company are formatted as `code` ([message entities](https://core.telegram.org/bots/api#messageentity)). Use fictional data only.

## Render deployment

1. Push this repository to GitHub (or another provider Render supports).
2. In the [Render dashboard](https://dashboard.render.com), choose **New → Blueprint** and connect the repository. Render reads `render.yaml`.
3. Enter the values for `MCP_AUTH_TOKEN`, `GOOGLE_SERVICE_ACCOUNT_B64` and `GOOGLE_SHEET_ID` when asked (they are marked `sync: false`). For notifications, also set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. On an existing Blueprint, add them under the service's **Environment** tab, since Render only asks for `sync: false` values when the Blueprint is first created.
4. Click **Deploy Blueprint**.
5. Check that `https://<your-service>.onrender.com/health` answers with status 200 and `{"commit": "<short hash>"}`.

## Deploying a change

After every code change:

1. Run the tests.
2. Scan what will be pushed for secrets and log files.
3. Commit and push to `main`.
4. Run the deploy script:

   ```powershell
   .venv\Scripts\python scripts\deploy.py
   ```

5. Report the result. If tools were added or removed, or their parameters or descriptions changed, click **Refresh tools list** on the connector in the Claude app.

The script checks that local `HEAD` equals `origin/main`, calls the [deploy hook](https://render.com/docs/deploy-hooks) and polls `/health` until it reports that commit. It exits with a non-zero code on failure or after 10 minutes. It needs `RENDER_DEPLOY_HOOK_URL` in `.env`; the URL is a secret and is never printed. If Render's auto-deploy is also on, a push deploys without the script too.

## Connecting an MCP client

The URL is `https://<your-service>.onrender.com/mcp`.

**Claude Code:**

```powershell
claude mcp add --transport http mini-crm https://<your-service>.onrender.com/mcp --header "Authorization: Bearer <your-token>"
```

This stores the token in your Claude Code configuration. In a shared `.mcp.json`, use `"Bearer ${MCP_AUTH_TOKEN}"` instead of the value.

**Python (FastMCP client):**

```python
import asyncio
import os

from fastmcp import Client


async def main():
    url = "https://<your-service>.onrender.com/mcp"
    async with Client(url, auth=os.environ["MCP_AUTH_TOKEN"]) as client:
        result = await client.call_tool("search_contacts", {"query": "example"})
        print(result.data)


asyncio.run(main())
```

Other clients work if they support Streamable HTTP and a custom `Authorization` header.

## Known limits

- **Cold starts:** a free Render instance spins down after 15 minutes without traffic; the next request takes about a minute. Some MCP clients may time out first. Just retry.
- **Free hours:** Render grants 750 free instance hours per workspace per month ([details](https://render.com/docs/free)).
- **Duplicate check:** it is reliable within one server instance. Edits made directly in the sheet, or a second instance, can bypass it.
- **Scale:** every call reads the whole sheet. Fine for a demo, not for large data.
- **Google quotas:** 60 reads and 60 writes per minute for the service account.
- **No rate limiting on `/mcp`**, which has a single shared token.
- **The form can be abused** within its limits: up to 50 junk contacts and messages a day can only be deleted by hand in the sheet. Someone can also use up the daily cap.
