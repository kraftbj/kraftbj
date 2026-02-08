# Email Parser — Specification & Implementation Plan

## Problem Statement

Personal and work inboxes accumulate massive volumes of email — newsletters, notifications, marketing, transactional messages, and actually important correspondence. Manually triaging this is unsustainable. The goal is an efficient email parser that:

1. **Classifies emails** into importance tiers so only what matters surfaces
2. **Identifies unsubscribe candidates** with actionable reporting
3. **Handles large inboxes** without choking on volume
4. **Supports multiple accounts** (personal + work) with separate rulesets

---

## Architecture Overview

```
┌──────────────────────────────────────────────────────┐
│                   email-parser CLI                   │
│          python3 scripts/email_parser.py             │
├──────────────┬───────────────┬───────────────────────┤
│   Commands   │   Pipeline    │    Output / Reports   │
│              │               │                       │
│  sync        │  fetch ──►    │  JSON to stdout       │
│  classify    │  parse ──►    │  Simplenote notes     │
│  digest      │  classify ──► │  Markdown digest      │
│  unsub-report│  store        │  Unsubscribe report   │
│  stats       │               │                       │
└──────┬───────┴───────┬───────┴───────────────────────┘
       │               │
       ▼               ▼
   IMAP/OAuth2    Local SQLite Cache
   (read-only)    ~/.openclaw/email/email_cache.db
```

### Key Design Decisions

- **IMAP, not API-first.** IMAP works with any provider (Gmail, Fastmail, self-hosted). Gmail API can be added later as an optimization but shouldn't be a prerequisite.
- **Read-only by default.** The parser never modifies, deletes, or moves emails unless an explicit destructive command is added later. Safety first.
- **Local SQLite cache.** Avoid re-fetching and re-parsing emails. Only fetch what's new since the last sync. This is the core efficiency mechanism.
- **Rule-based classification first, LLM optional.** Heuristic rules are fast, free, and deterministic. LLM classification can be layered on for ambiguous cases but should not be the default path for every email.
- **JSON output to stdout.** Follows the same pattern as the Simplenote skill — structured output the agent can parse conversationally.

---

## Data Model

### Email Record (SQLite)

```sql
CREATE TABLE emails (
    message_id    TEXT PRIMARY KEY,   -- Message-ID header (globally unique)
    account       TEXT NOT NULL,      -- e.g. "personal", "work"
    mailbox       TEXT NOT NULL,      -- e.g. "INBOX", "Sent"
    from_addr     TEXT,
    from_name     TEXT,
    to_addrs      TEXT,               -- JSON array
    cc_addrs      TEXT,               -- JSON array
    subject       TEXT,
    date          TEXT,               -- ISO 8601
    size_bytes    INTEGER,
    has_attachments BOOLEAN,

    -- Classification fields
    category      TEXT,               -- "important", "notification", "newsletter", "marketing", "transactional", "spam-like"
    importance    INTEGER DEFAULT 0,  -- 0-100 score

    -- Unsubscribe tracking
    has_unsubscribe   BOOLEAN,
    unsubscribe_link  TEXT,           -- List-Unsubscribe header value
    unsubscribe_type  TEXT,           -- "link", "mailto", "one-click"

    -- Metadata
    body_preview  TEXT,               -- First ~500 chars, plaintext
    synced_at     TEXT,               -- When we fetched this
    classified_at TEXT                -- When classification ran
);

CREATE INDEX idx_account_date ON emails(account, date DESC);
CREATE INDEX idx_category ON emails(category);
CREATE INDEX idx_from_addr ON emails(from_addr);
```

### Sender Profile (aggregated)

```sql
CREATE TABLE sender_profiles (
    from_addr       TEXT PRIMARY KEY,
    from_name       TEXT,
    account         TEXT,
    total_count     INTEGER,
    first_seen      TEXT,
    last_seen       TEXT,
    avg_frequency   REAL,             -- emails per week
    category        TEXT,             -- most common category
    has_unsubscribe BOOLEAN,
    read_rate       REAL,             -- 0.0-1.0 if IMAP flags available
    importance_avg  REAL
);
```

---

## Classification System

### Tier 1: Header-Based Rules (fast, runs on every email)

These run purely on headers — no body parsing needed. This is where efficiency matters most.

| Signal | Category | Rationale |
|--------|----------|-----------|
| `List-Unsubscribe` header present | newsletter / marketing | Legit senders include this; it's the strongest bulk-mail signal |
| `Precedence: bulk` or `list` | newsletter | Standard header for mailing lists |
| `X-Mailer` matches known bulk senders (Mailchimp, SendGrid, Constant Contact, etc.) | marketing | Sent via ESP = bulk |
| From address matches a known contact list | important | Direct correspondence |
| To/CC has only you (no list recipients) | likely important | Personal message |
| `Auto-Submitted` header present | transactional / notification | Automated system email |
| From address is `noreply@`, `no-reply@`, `notifications@`, `alerts@` | notification | System-generated |
| Subject matches patterns: "Your order", "Receipt", "Invoice", "Password reset" | transactional | Service emails |
| From domain matches your own work domain | important | Internal work email |

### Tier 2: Sender Frequency Analysis (runs on aggregated data)

After building sender profiles from the cache:

- **High frequency (>3/week) + has unsubscribe** → likely newsletter/marketing
- **High frequency + no unsubscribe + from_domain = your org** → likely important work thread
- **One-time sender + unsubscribe header** → almost certainly marketing
- **Sender you've never replied to** (if Sent folder is synced) → lower importance

### Tier 3: Body Heuristics (optional, runs on body_preview)

- Ratio of links to text (high = marketing)
- Presence of tracking pixels (1x1 images)
- "Unsubscribe" text in body footer
- Promotional language density ("limited time", "% off", "click here")

### Tier 4: LLM Classification (optional, on-demand)

For emails that don't clearly fit a category after Tiers 1-3, the agent can be asked to classify them conversationally. This is **not** automated — it's triggered by the user asking "what's important in my inbox?" and the agent calling the classify command with `--use-llm` for the ambiguous batch.

### Importance Scoring (0-100)

```
Base score: 50

+30  Direct message to you only (not CC, not list)
+20  From someone you've emailed before (in Sent)
+20  From your work domain (for work account)
+10  Has your name in body (not just To header)
+10  Marked as high priority (X-Priority header)
-20  Has List-Unsubscribe header
-20  From noreply/notifications address
-30  From known ESP (Mailchimp, SendGrid, etc.)
-10  Precedence: bulk
-10  High sender frequency (>5/week)

Clamp to 0-100
```

---

## CLI Commands

### `sync` — Fetch new emails into cache

```bash
python3 scripts/email_parser.py sync --account personal --days 30
python3 scripts/email_parser.py sync --account work --mailbox INBOX
python3 scripts/email_parser.py sync --account personal --full  # initial full sync
```

**Efficiency features:**
- Uses IMAP `UID` tracking — only fetches messages newer than the last synced UID
- Headers-only fetch by default (`BODY.PEEK[HEADER]`) — body fetched on demand
- Batches IMAP commands (fetch 100 UIDs at a time)
- Stores a `last_synced_uid` per account+mailbox in a metadata table
- `--full` does an initial sync of all messages (headers only) — expects this to take a while on large inboxes but only happens once

### `classify` — Run classification on unclassified emails

```bash
python3 scripts/email_parser.py classify --account personal
python3 scripts/email_parser.py classify --reclassify  # rerun on all
```

Runs the tiered classification system on all emails where `classified_at IS NULL`. Fast because it's operating on local cached data.

### `digest` — Generate a summary of what matters

```bash
python3 scripts/email_parser.py digest --account work --days 1
python3 scripts/email_parser.py digest --account personal --days 7
```

Output (JSON):

```json
{
  "period": "2026-02-01 to 2026-02-08",
  "account": "personal",
  "total_emails": 247,
  "breakdown": {
    "important": 12,
    "notification": 45,
    "newsletter": 89,
    "marketing": 78,
    "transactional": 18,
    "uncategorized": 5
  },
  "important_emails": [
    {
      "from": "Jane Smith <jane@example.com>",
      "subject": "Re: Weekend plans",
      "date": "2026-02-07T14:30:00",
      "importance": 85
    }
  ],
  "top_senders": [
    {"from": "notifications@github.com", "count": 34, "category": "notification"},
    {"from": "deals@store.com", "count": 22, "category": "marketing"}
  ]
}
```

### `unsub-report` — Unsubscribe candidate report

```bash
python3 scripts/email_parser.py unsub-report --account personal
python3 scripts/email_parser.py unsub-report --account personal --min-count 5
```

Output (JSON):

```json
{
  "account": "personal",
  "total_unsubscribable_senders": 47,
  "estimated_emails_per_month": 312,
  "candidates": [
    {
      "from_addr": "deals@retailer.com",
      "from_name": "Big Retailer",
      "total_emails": 89,
      "emails_last_30d": 14,
      "first_seen": "2025-03-12",
      "category": "marketing",
      "importance_avg": 8,
      "unsubscribe_type": "one-click",
      "unsubscribe_link": "https://retailer.com/unsub/abc123",
      "recommendation": "strong_unsub"
    },
    {
      "from_addr": "weekly@newsletter.com",
      "from_name": "Interesting Newsletter",
      "total_emails": 52,
      "emails_last_30d": 4,
      "category": "newsletter",
      "importance_avg": 35,
      "unsubscribe_type": "link",
      "unsubscribe_link": "https://newsletter.com/unsub",
      "recommendation": "consider_unsub"
    }
  ]
}
```

**Recommendation logic:**

| Recommendation | Criteria |
|----------------|----------|
| `strong_unsub` | importance_avg < 15 AND frequency > 2/week |
| `unsub` | importance_avg < 25 AND frequency > 1/week |
| `consider_unsub` | importance_avg < 40 AND has_unsubscribe |
| `keep` | importance_avg >= 40 OR frequency < 1/month |

### `stats` — Inbox statistics

```bash
python3 scripts/email_parser.py stats --account personal
```

Quick aggregate stats: total emails, emails per day, top senders, category breakdown, busiest days/hours.

---

## Account Configuration

Stored in `~/.openclaw/email/accounts.json`:

```json
{
  "accounts": {
    "personal": {
      "imap_host": "imap.fastmail.com",
      "imap_port": 993,
      "username": "user@fastmail.com",
      "auth_type": "password",
      "credential_env": "EMAIL_PERSONAL_PASSWORD",
      "mailboxes": ["INBOX"],
      "my_addresses": ["user@fastmail.com", "user@gmail.com"],
      "known_contacts": []
    },
    "work": {
      "imap_host": "imap.gmail.com",
      "imap_port": 993,
      "username": "user@company.com",
      "auth_type": "oauth2",
      "credential_env": "EMAIL_WORK_OAUTH_TOKEN",
      "mailboxes": ["INBOX", "[Gmail]/Sent Mail"],
      "my_addresses": ["user@company.com"],
      "my_domain": "company.com",
      "known_contacts": []
    }
  }
}
```

---

## Implementation Plan

### Phase 1: Core Infrastructure
- [ ] Project scaffolding (`scripts/email_parser.py`, `SKILL.md`)
- [ ] SQLite database setup and schema migrations
- [ ] Account configuration loader
- [ ] IMAP connection manager with connection pooling and error handling

### Phase 2: Sync Engine
- [ ] IMAP UID-based incremental sync
- [ ] Header-only fetch with on-demand body fetch
- [ ] Batch processing (100 messages per IMAP command)
- [ ] Progress reporting for large syncs
- [ ] Sent folder sync (for reply-tracking in classification)

### Phase 3: Classification Engine
- [ ] Tier 1: Header-based rule engine
- [ ] Tier 2: Sender frequency analysis
- [ ] Importance scoring
- [ ] Unsubscribe header detection and parsing (`List-Unsubscribe`, `List-Unsubscribe-Post` for one-click)

### Phase 4: Reporting
- [ ] `digest` command — importance-sorted email summary
- [ ] `unsub-report` command — unsubscribe candidates with recommendations
- [ ] `stats` command — inbox analytics

### Phase 5: Agent Integration
- [ ] `SKILL.md` with natural language examples
- [ ] Integration with Simplenote skill (save digest as a note)
- [ ] Optional: `--format markdown` output for direct note creation

### Phase 6 (Future): Enhancements
- [ ] Gmail API support for faster sync on Google accounts
- [ ] Tier 3 body heuristics
- [ ] LLM classification for ambiguous emails (`--use-llm` flag)
- [ ] Custom user rules (YAML-based rule definitions)
- [ ] "Train" command — user marks emails as important/not to improve scoring weights
- [ ] Scheduled sync via cron/systemd timer

---

## Efficiency Considerations

| Concern | Mitigation |
|---------|------------|
| Large inbox (50k+ emails) | Headers-only sync; body fetched on-demand. Initial full sync is a one-time cost. |
| Repeated syncs | UID-based incremental — only fetches new messages since last sync. |
| Classification speed | Tier 1 (header rules) processes ~10k emails/sec on cached data. No network calls. |
| Database growth | ~1KB per email record (headers + preview). 50k emails = ~50MB. Trivial. |
| IMAP connection limits | Single connection, batched commands. Reuse connections within a session. |
| Multiple accounts | Accounts processed sequentially. Could parallelize later if needed. |

---

## Dependencies

```
imapclient        # Modern IMAP library (better than stdlib imaplib)
email              # stdlib — email parsing
sqlite3            # stdlib — local cache
```

Minimal dependency footprint. `imapclient` is the only external dependency for Phase 1-4.

---

## Security Notes

- Credentials stored in environment variables, never in config files
- OAuth2 support for providers that require it (Gmail)
- IMAP connections use TLS (port 993) exclusively
- Read-only IMAP access — the tool never modifies server-side state
- Local cache is user-readable only (`chmod 600`)
- No email body content is ever sent to external services unless the user explicitly requests LLM classification

---

## Open Questions for User Input

1. **Which email providers?** Gmail, Fastmail, Outlook, self-hosted? This affects auth strategy.
2. **Inbox size?** Rough order of magnitude — thousands or tens of thousands? Affects initial sync approach.
3. **Existing filters?** Do you already have server-side filters/labels? We could leverage those as classification signals.
4. **What does "important" mean to you?** Direct human correspondence? Specific senders? Specific topics? The scoring weights should reflect your priorities.
5. **Output preference?** JSON to stdout (like Simplenote skill), markdown files, Simplenote notes, or all of the above?
6. **How often would you run this?** Daily? On-demand when chatting with the agent? This affects whether we need a background sync daemon.
