# App Store Churn & Crash Radar — Android + iOS (Zero-Server MIT GitHub Action)

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+ Stdlib Only](https://img.shields.io/badge/dependencies-0-2ea44f)](scripts/run_radar.py)
[![Webhook Channels](https://img.shields.io/badge/alerts-Slack%20%7C%20Discord%20%7C%20Feishu%20%7C%20DingTalk-crimson)](#supported-webhook-channels)

<!-- APIFY_AFFILIATE_ANCHOR: append ?fpr=YOUR_ID to Apify links below once Wise affiliate is active -->

Catch **1–3 star reviews**, **multilingual pain-point spikes**, and **post-release app version crash regressions** across both **Google Play Store** and **Apple App Store** in a single daily alert to **Slack, Discord, Feishu (Lark), or DingTalk** — running entirely on **GitHub Actions** with **zero servers**, **zero external Python packages**, and **strict silence when no new negative reviews appear**.

Powered by the `256 MB` pure-HTTP **[Google Play & Apple App Store Reviews Scraper & Monitor](https://apify.com/kkhome/google-play-reviews-scraper)** (`onlyNewReviews: true` + `maxStars: 3`, 7 zero-LLM multilingual `painTags`, and unified Android/iOS output schema).

---

## 3-Minute Fork & Setup Guide

### Step 1: Fork This Repository
Click **Fork** in the top-right corner of GitHub.

### Step 2: Add Two Repository Secrets
Go to **Settings -> Secrets and variables -> Actions -> Secrets** and create:

| Secret Name | Where to Get It |
| :--- | :--- |
| `APIFY_TOKEN` | Create a free Apify account (**$5/month free credit included**) and copy your token from [Apify Console -> Integrations](https://console.apify.com/settings/integrations) <!-- APIFY_AFFILIATE_ANCHOR: signup/console ?fpr=YOUR_ID --> |
| `WEBHOOK_URL` | Create an incoming **HTTPS** webhook in Slack, Discord, Feishu/Lark, or DingTalk |

### Step 3: Configure Your Apps (Repository Variables)
Go to **Settings -> Secrets and variables -> Actions -> Variables** and set:

| Variable Name | Example Value | Default |
| :--- | :--- | :--- |
| `TARGET_APPS` | `com.spotify.music,324684580` (mix Google Play package IDs, Apple numeric IDs, or full store URLs) | `com.spotify.music,324684580` |
| `MIN_STARS` | `1` | `1` |
| `MAX_STARS` | `3` (use `2` for severe 1–2★ crash alerts) | `3` |
| `COUNTRY` | `us` (`gb`, `de`, `jp`, `br`, `kr`, `cn`, etc.) | `us` |
| `LANG` | `en` (`zh`, `ja`, `ko`, `es`, `pt`, `de`, `fr`) | `en` |
| `PAIN_TAG_FILTER` | `any` (`crash_bug`, `billing_subscription`, `login_auth`, `performance_lag`, `ads_spam`, `missing_feature`, `customer_support`) | `any` |
| `KEYWORD` | *(empty)* or e.g. `refund` | *(empty)* |
| `MONITOR_KEY` | `daily-churn-radar` (KVS dedup namespace) | `daily-churn-radar` |
| `CRASH_SPIKE_THRESHOLD` | `2` (flags `appVersion` regression badge when `>= N` `crash_bug` hits occur) | `2` |
| `WEBHOOK_PLATFORM` | `auto` (`slack`, `discord`, `feishu`, `dingtalk`) | `auto` |
| `MAX_REVIEWS` | `100` | `100` |

### Step 4: Run Your First Check
Open **Actions** -> select **Daily App Store Churn & Crash Radar** -> click **Run workflow**.
- First run baselines existing reviews inside Apify's Named Key-Value Store (`noctua-mobile-reviews-state`).
- Subsequent daily runs (UTC `10:00`) emit **only brand-new negative reviews (`isNewReview: true`)**, roll up top `painTags`, and highlight any `appVersion` experiencing a `crash_bug` regression spike.
- If **0 new negative reviews** arrived, the Action exits silently — zero alert fatigue.

---

## Transparent Pricing & Apify Free Tier Limits

- **GitHub Actions Runner**: **$0** (zero-dependency Python stdlib completes in seconds).
- **Apify Free Tier Preview**:
  - Includes **$5/month free credit**.
  - Because `onlyNewReviews: true` and multi-app dual-store monitoring (`>1` app) are premium monitoring modes, **Apify's Free tier cleanly caps each run to 1 app and 3 preview reviews** so you can validate Slack/Discord/Feishu/DingTalk formatting end-to-end for **$0** without failing.
- **Upgrading to Any Paid Apify Plan**:
  - Unlocks unlimited multi-app Android + iOS tracking, full cross-run `onlyNewReviews` history, and up to **10,000 reviews/run**.
  - Transparent Pay-Per-Event pricing on **[`kkhome/google-play-reviews-scraper`](https://apify.com/kkhome/google-play-reviews-scraper)** <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->:
    - `$0.003` per run start
    - `$0.002` per app metadata lookup (set `INCLUDE_APP_DETAILS=false` if not needed)
    - `$0.30 / 1,000 reviews` (includes all 7 multilingual `painTags` at $0 LLM cost)

> **Example monthly cost on a paid Apify plan**: Monitoring your Android + iOS apps daily (~30 runs/month, 2 apps, ~40 new 1–3★ reviews/day = 1,200 reviews/month) costs roughly **$0.57/month** (`30 × $0.003 + 60 × $0.002 + 1,200 × $0.0003`).

---

## Supported Webhook Channels

`scripts/run_radar.py` auto-detects the chat channel from `WEBHOOK_URL` (or respects `WEBHOOK_PLATFORM`):

1. **Slack** (`https://hooks.slack.com/services/...`) — Block Kit digest with Android/iOS split, `painTags` tally, version regression callout, and top negative quotes.
2. **Discord** (`https://discord.com/api/webhooks/...`) — Color-coded Embeds (turns red automatically on version crash regression!).
3. **Feishu / Lark (飞书)** (`https://open.feishu.cn/open-apis/bot/v2/hook/...` or `open.larksuite.com`) — Native `interactive` card (switches header template to `red` on crash regression, `orange` otherwise).
4. **DingTalk (钉钉)** (`https://oapi.dingtalk.com/robot/send?...`) — Clean Markdown digest with regression alert sub-section.

### Security Built In
- Enforces **HTTPS-only** Webhook URLs and rejects `localhost`, `127.0.0.1`, private RFC-1918 networks, cloud metadata endpoints (`169.254.169.254`), and embedded credentials.
- Uses **zero third-party PyPI packages** — Python standard library only.
- Least-privilege workflow (`permissions: contents: read`).

---

## Try One-Click Public Task Presets First

- [Google Play 1–3 Star Churn Monitor](https://apify.com/kkhome/google-play-reviews-scraper/google-play-1-to-3-star-churn-monitor) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->
- [Apple App Store Competitor Reviews](https://apify.com/kkhome/google-play-reviews-scraper/apple-app-store-competitor-reviews) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->
- [iOS & Android Dual-Store Pain Tracker](https://apify.com/kkhome/google-play-reviews-scraper/ios-android-dual-store-pain-tracker) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->
- [App Version Crash Regression Monitor](https://apify.com/kkhome/google-play-reviews-scraper/app-version-crash-regression-monitor) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->

---

## Local Testing & Unit Tests

```bash
# Dry-run locally without sending a webhook
APIFY_TOKEN="apify_api_..." TARGET_APPS="com.spotify.music,324684580" DRY_RUN=true python3 scripts/run_radar.py

# Run offline unit tests (mocks Apify API & all 4 webhook platforms)
pytest -v tests/test_reviews_action.py
```

---

## Disclosure & License

Released under the [MIT License](LICENSE). Built and maintained independently by **Noctua Data** (`kkhome`) using AI-assisted engineering. Queries strictly public Google Play pages/RPC endpoints and official Apple iTunes/RSS feeds without bypassing authentication or anti-bot walls. Not affiliated with Google LLC or Apple Inc.
