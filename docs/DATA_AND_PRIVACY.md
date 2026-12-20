# Data and privacy

What the mobile backend stores, where it goes, how long it's kept, and what account deletion does. The public
Privacy Policy (`/privacy`, source `app/legal/privacy.html`) must stay consistent with this page.

## What is stored

| Data | Where | Notes |
|---|---|---|
| Name, email, password hash, verification status | `public.users` (shared with the website) | Django's table; we insert and update, never delete. |
| Username, birth year, school, city, country, MUN experience, app status | `mobile.profiles` | All optional. School is never shown to other students. |
| Sign-in sessions (refresh tokens, hashed) and email codes (hashed) | `mobile.refresh_tokens`, `mobile.email_codes` | Cleaned up automatically (below). |
| MUN practice sessions (scores, report) | `mobile.mun_sessions` | Text only. |
| Feedback reports from every section (Chanakya, Academy, MUN, debates): scores, the report, the transcript inside it | `mobile.reports` | Text only. My Growth's history and charts on every phone. |
| Debates vs AI | `public.debate_sessions`, `debate_messages`, `debate_results`, `user_debate_stats` | Shown in the student's website history. |
| Live debates (challenge, room events, turn transcripts, verdict, private reports) | `mobile.challenges`, `live_events`, `live_results` | Also saved to the website's debate tables as PVP. |
| Reports and blocks | `mobile.user_reports`, `mobile.blocks` | For moderation. |
| Push tokens | `mobile.push_tokens` | Removed on sign-out, when notifications are switched off, or when Expo says the device is gone. |
| Notification log | `mobile.notifications` | Title, body, delivery counts. |
| Feedback email log and email preferences | `mobile.sent_emails`, `mobile.profiles` (`email_reports`, `parent_summary`) | Which report or week was emailed, skipped (and why) or failed; no email content. "Email me my feedback reports" (on by default, verified accounts only) and whether the parent asked for the weekly summary (off until they follow the link we email them). |
| AI usage (no transcripts: tokens, seconds, time, success, answer language) | `mobile.ai_calls` | For cost and reliability. |
| Usage counters (Chanakya sessions and messages, judge reports, debates against the AI, MUN sessions) | `mobile.usage_counters`, `mobile.usage_unlocks` | Counts only, per India day / week (from Monday) / month / all time; which debate or MUN run a Pro feedback or session was counted for. |
| Plans and purchases | `mobile.entitlements`, `mobile.plan_credits`, `mobile.purchases` | Plan, status and dates; pack credits; purchase history (product, amount, provider id). No card or UPI details ever reach us. Purchase records are kept after account deletion for tax law. |
| Admin audit log | `mobile.audit_log` | Who changed what, from which IP. |

**Audio is never stored.** Recordings go from the phone to Deepgram for transcription and are discarded. Live voice
goes through LiveKit in real time without recording.

## Processors

| Processor | Purpose | Data |
|---|---|---|
| Google (Gemini API) | Feedback, Points of Information, opponent, judge, Chanakya coaching | Transcripts, chat messages, topic, country, comfort language |
| Deepgram | Speech to text | Audio (not retained by us) |
| LiveKit | Live debate voice | Real-time audio |
| Neon | Database | Everything above |
| Render | Hosting | Everything in transit |
| Resend | Email codes, feedback reports by email, parents' weekly summary | Email address, name; a report's score, feedback lines and topic; a week's session count and scores |
| Expo | Push delivery | Push token, notification text |

## Retention

The clean-up job (`app/jobs.py`, daily) enforces:

| Data | Kept for |
|---|---|
| Email codes | 1 day after expiry |
| Refresh tokens | 30 days after expiry or revocation |
| Rate-limit counters | 2 days |
| Admin sessions | 30 days after expiry or revocation |
| Notification log | 90 days |
| Feedback email log | 90 days |
| AI usage log | 400 days |
| Daily free-limit counters | 30 days |
| Weekly free-limit counters | 60 days |
| Unanswered challenges | marked expired after 48 hours |
| Accounts and practice history | until the student deletes the account |

## Account deletion

Triggered by the student (Profile → Delete account, password required) or by a super admin. `erase_student` in
`app/modules/me/router.py`:

- **Deletes:**
  - profile, refresh tokens, email codes, push tokens;
  - MUN sessions, feedback reports, the feedback email log and free-limit counters;
  - the student's turn transcripts in live debates and their private live reports;
  - blocks (both directions) and reports the student filed;
  - rate-limit counters keyed by their email.
- **Cancels** open challenges.
- **Anonymises:**
  - the shared `users` row (name "Deleted user", random email, unusable password, inactive);
  - the student's messages in the website's debate transcripts (`[deleted]`);
  - the user id on AI usage rows.
- **Keeps:**
  - reports *about* the student, for the moderation record;
  - debate results opponents took part in, which now show "Deleted user".
- **Records** the deletion in `mobile.account_deletions`.

## Children

Most students are under 18. Today:
- the app asks under-18s to involve a parent or guardian;
- there is no verified parental consent (a product decision to add later);
- schools aren't shown to other students;
- reporting, blocking and moderation are in place.

Under India's DPDP Act, verifiable parental consent for under-18s is expected. Plan it before a public launch.
