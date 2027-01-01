#!/usr/bin/env python3
"""Google Play & Apple App Store 双端 1–3 星新增差评雷达脚本（纯 Python 标准库，零外部依赖）。

调用 Apify 云端纯 HTTP Actor `kkhome/google-play-reviews-scraper`（`onlyNewReviews: true` + `maxStars: 3`），
汇总多语言痛点标签（`painTags`）与版本崩溃回归（`appVersion` + `crash_bug`）并推送至 Slack / Discord / 飞书 / 钉钉；
无新差评时严格静默不打扰。
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from typing import Any

# Apify 目标 Actor Slug 与商店地址
ACTOR_SLUG = "kkhome~google-play-reviews-scraper"
ACTOR_STORE_URL = "https://apify.com/kkhome/google-play-reviews-scraper"
DEFAULT_APIFY_API_BASE = "https://api.apify.com/v2"

# 支持的四种群聊推送平台
SUPPORTED_PLATFORMS = ("slack", "discord", "feishu", "dingtalk")

# 支持的七类零 LLM 确定性痛点标签枚举
VALID_PAIN_TAGS = {
    "any",
    "crash_bug",
    "billing_subscription",
    "login_auth",
    "performance_lag",
    "ads_spam",
    "missing_feature",
    "customer_support",
}

# 单次推送最多展示的代表性差评明细条数与单条文本最大字符数
MAX_DISPLAY_REVIEWS = 8
MAX_SNIPPET_CHARS = 180


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    """将环境变量字符串安全解析为布尔值。"""
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


def _parse_int(raw: str | None, default: int, *, minimum: int = 0, maximum: int = 10000) -> int:
    """将环境变量字符串安全解析为限定区间整数。"""
    if raw is None or not raw.strip():
        return default
    try:
        val = int(float(raw.strip()))
    except ValueError:
        return default
    return max(minimum, min(val, maximum))


def parse_target_apps(raw: str | None) -> list[str]:
    """解析逗号、分号或换行分隔的目标应用列表（兼容 Google Play 包名、Apple 数字 ID 与完整商店链接）。"""
    if not raw:
        return []
    out: list[str] = []
    for part in re.split(r"[,;\n\r]+", raw):
        cleaned = part.strip()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def validate_webhook_url(url: str) -> str:
    """严格校验 Webhook URL 安全性：强制 HTTPS 且拦截回环、私网、链路本地及含账密地址。"""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("Webhook URL 不能为空，请在 Secrets 中配置 WEBHOOK_URL。")

    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Webhook URL 必须使用 https:// 协议，当前协议为: {parsed.scheme or '空'}")

    if parsed.username or parsed.password:
        raise ValueError("Webhook URL 不允许内嵌用户名或密码凭据。")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Webhook URL 缺少合法主机名。")

    # 拦截本机域名与保留内网后缀，避免误配引发 SSRF
    blocked_hosts = {"localhost", "localhost.localdomain", "ip6-localhost", "metadata.google.internal"}
    if host in blocked_hosts or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError(f"Webhook URL 主机名不允许指向本地或内网地址: {host}")

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise ValueError(f"Webhook URL 不允许指向私网或回环 IP: {host}")

    return cleaned


def detect_webhook_platform(webhook_url: str, configured: str = "auto") -> str:
    """根据显式配置或 Webhook 域名自动识别推送通道（Slack / Discord / 飞书 / 钉钉）。"""
    override = (configured or "auto").strip().lower()
    if override == "lark":
        return "feishu"
    if override in SUPPORTED_PLATFORMS:
        return override

    host = (urllib.parse.urlparse(webhook_url).hostname or "").lower()
    if "discord.com" in host or "discordapp.com" in host:
        return "discord"
    if "feishu.cn" in host or "larksuite.com" in host:
        return "feishu"
    if "dingtalk.com" in host:
        return "dingtalk"
    if "slack.com" in host:
        return "slack"
    return "slack"


def build_actor_payload(
    *,
    apps: list[str],
    min_stars: int = 1,
    max_stars: int = 3,
    country: str = "us",
    lang: str = "en",
    pain_tag_filter: str = "any",
    keyword: str = "",
    monitor_key: str = "daily-churn-radar",
    include_app_details: bool = True,
    max_reviews: int = 100,
) -> dict[str, Any]:
    """构造与 `kkhome/google-play-reviews-scraper` 严格对齐的双端增量差评入参。"""
    lo = max(1, min(min_stars, 5))
    hi = max(1, min(max_stars, 5))
    if lo > hi:
        lo, hi = hi, lo

    pain = (pain_tag_filter or "any").strip().lower()
    if pain not in VALID_PAIN_TAGS:
        pain = "any"

    clean_country = re.sub(r"[^a-z]", "", (country or "us").strip().lower())[:2] or "us"
    clean_lang = re.sub(r"[^a-z0-9_-]", "", (lang or "en").strip().lower())[:10] or "en"
    clean_monitor = re.sub(r"[^A-Za-z0-9_-]", "_", (monitor_key or "daily-churn-radar").strip())[:60]

    return {
        "apps": apps,
        "minStars": lo,
        "maxStars": hi,
        "sort": "newest",
        "country": clean_country,
        "lang": clean_lang,
        "onlyNewReviews": True,
        "monitorKey": clean_monitor or "daily-churn-radar",
        "painTagFilter": pain,
        "keyword": (keyword or "").strip(),
        "includeAppDetails": bool(include_app_details),
        "maxReviews": max(1, min(max_reviews, 10000)),
    }


def filter_new_negative_reviews(raw_items: Any, *, max_stars: int = 3) -> list[dict[str, Any]]:
    """筛选真正新增且符合星级上限的差评记录（剔除 isNewReview=False 与重复 reviewId）。"""
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if item.get("isNewReview") is False:
            continue
        rating = item.get("rating")
        if isinstance(rating, (int, float)) and int(rating) > max_stars:
            continue
        review_id = str(item.get("reviewId") or "").strip()
        store = str(item.get("store") or "")
        app_id = str(item.get("appId") or "")
        if not review_id and not item.get("text"):
            continue
        dedup_key = f"{store}:{app_id}:{review_id}" if review_id else f"{store}:{app_id}:{item.get('text', '')[:64]}"
        if dedup_key in seen_ids:
            continue
        seen_ids.add(dedup_key)
        out.append(item)
    return out


def analyze_churn_reviews(
    reviews: list[dict[str, Any]],
    *,
    crash_spike_threshold: int = 2,
    country: str = "us",
) -> dict[str, Any]:
    """汇总双端差评分布、痛点标签排行，并自动识别发生崩溃回归的应用版本。"""
    store_counts: Counter[str] = Counter()
    pain_counts: Counter[str] = Counter()
    app_counts: Counter[str] = Counter()
    version_buckets: dict[tuple[str, str, str, str], dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "crashCount": 0, "ratingSum": 0, "oneStarCount": 0}
    )

    rating_sum = 0
    for rev in reviews:
        store = str(rev.get("store") or "unknown")
        app_id = str(rev.get("appId") or "unknown")
        app_name = str(rev.get("appName") or app_id)
        version = str(rev.get("appVersion") or "").strip()
        rating = int(rev.get("rating") or 1)
        tags = [str(t).strip() for t in (rev.get("painTags") or []) if str(t).strip()]

        store_counts[store] += 1
        app_counts[f"{app_name} ({'Android' if store == 'google_play' else 'iOS' if store == 'apple_app_store' else store})"] += 1
        rating_sum += rating
        for tag in tags:
            pain_counts[tag] += 1

        if version:
            bucket = version_buckets[(store, app_id, app_name, version)]
            bucket["count"] += 1
            bucket["ratingSum"] += rating
            if rating == 1:
                bucket["oneStarCount"] += 1
            if "crash_bug" in tags:
                bucket["crashCount"] += 1

    # 检测存在明显崩溃或严重 1 星回归的版本
    threshold = max(1, crash_spike_threshold)
    regression_alerts: list[dict[str, Any]] = []
    for (store, app_id, app_name, version), stats in version_buckets.items():
        cnt = stats["count"]
        crashes = stats["crashCount"]
        crash_rate = round((crashes / cnt) * 100.0, 1) if cnt else 0.0
        avg_r = round(stats["ratingSum"] / cnt, 2) if cnt else 0.0
        if crashes >= threshold or (cnt >= 2 and crashes >= 1 and crash_rate >= 50.0):
            regression_alerts.append(
                {
                    "store": store,
                    "appId": app_id,
                    "appName": app_name,
                    "appVersion": version,
                    "negativeReviews": cnt,
                    "crashReports": crashes,
                    "crashRatePct": crash_rate,
                    "avgRating": avg_r,
                }
            )
    regression_alerts.sort(key=lambda x: (-x["crashReports"], -x["negativeReviews"], x["avgRating"]))

    # 精选最具代表性的高优先级差评（按星级升序、点赞数降序）
    prioritized = sorted(
        reviews,
        key=lambda r: (
            int(r.get("rating") or 5),
            -int(r.get("thumbsUp") or 0),
            -len(r.get("painTags") or []),
        ),
    )

    avg_rating = round(rating_sum / len(reviews), 2) if reviews else 0.0
    return {
        "totalNewReviews": len(reviews),
        "avgRating": avg_rating,
        "country": country.upper(),
        "generatedAtUtc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "byStore": {
            "google_play": store_counts.get("google_play", 0),
            "apple_app_store": store_counts.get("apple_app_store", 0),
        },
        "byApp": dict(app_counts.most_common()),
        "painTags": dict(pain_counts.most_common()),
        "regressionAlerts": regression_alerts,
        "topReviews": prioritized[:MAX_DISPLAY_REVIEWS],
    }


def _store_badge(store: str) -> str:
    """将内部 store 标识转换为易读双端标签。"""
    if store == "google_play":
        return "Android"
    if store == "apple_app_store":
        return "iOS"
    return store or "Store"


def _truncate_text(text: Any, limit: int = MAX_SNIPPET_CHARS) -> str:
    """将差评正文压缩为单行并在超长时优雅截断。"""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) <= limit:
        return cleaned or "(no comment body)"
    return cleaned[: limit - 1].rstrip() + "…"


def _format_review_line(rev: dict[str, Any]) -> str:
    """格式化单条代表性差评摘要行。"""
    badge = _store_badge(str(rev.get("store") or ""))
    app_name = str(rev.get("appName") or rev.get("appId") or "App")
    stars = int(rev.get("rating") or 1)
    ver = str(rev.get("appVersion") or "").strip()
    ver_str = f" v{ver}" if ver else ""
    tags = [str(t) for t in (rev.get("painTags") or []) if str(t).strip()]
    tag_str = f" [{', '.join(tags)}]" if tags else ""
    title = str(rev.get("title") or "").strip()
    body = _truncate_text(rev.get("text"))
    snippet = f"{title}: {body}" if title else body
    thumbs = int(rev.get("thumbsUp") or 0)
    helpful = f" (+{thumbs} helpful)" if thumbs > 0 else ""
    return f"[{badge}] {app_name}{ver_str} · {stars}★{tag_str}{helpful} — \"{snippet}\""


def _format_regression_lines(alerts: list[dict[str, Any]]) -> list[str]:
    """将版本崩溃回归告警列表格式化为高优先级提示行。"""
    lines: list[str] = []
    for item in alerts[:5]:
        badge = _store_badge(item["store"])
        lines.append(
            f"REGRESSION [{badge}] {item['appName']} v{item['appVersion']}: "
            f"{item['crashReports']} crash_bug / {item['negativeReviews']} neg reviews "
            f"({item['crashRatePct']}% crash rate, avg {item['avgRating']}★)"
        )
    return lines


def format_slack_payload(summary: dict[str, Any]) -> dict[str, Any]:
    """构造 Slack Block Kit 双端差评与版本回归告警载荷。"""
    total = summary["totalNewReviews"]
    gp = summary["byStore"]["google_play"]
    ios = summary["byStore"]["apple_app_store"]
    pain_text = ", ".join(f"`{k}` ({v})" for k, v in summary["painTags"].items()) or "None tagged"
    alerts = summary["regressionAlerts"]
    alert_tag = f" · {len(alerts)} Version Regression Alert(s)" if alerts else ""
    fallback = f"App Store Churn Radar: {total} new 1-3★ review(s) (Android: {gp}, iOS: {ios}){alert_tag}"

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"App Store Churn Radar ({total} New 1-3★ · {summary['country']})",
                "emoji": False,
            },
        },
        {
            "type": "section",
            "fields": [
                {
                    "type": "mrkdwn",
                    "text": f"*Dual-Store Split:*\nAndroid: {gp} | iOS: {ios} (Avg {summary['avgRating']}★)",
                },
                {"type": "mrkdwn", "text": f"*Top Pain Tags:*\n{pain_text}"},
            ],
        },
    ]

    if alerts:
        reg_text = "\n".join(f"• *{line}*" for line in _format_regression_lines(alerts))
        blocks.append({"type": "divider"})
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Version Crash Regression Alerts:*\n{reg_text}"},
            }
        )

    blocks.append({"type": "divider"})
    for rev in summary["topReviews"]:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": _format_review_line(rev)},
            }
        )

    remaining = total - len(summary["topReviews"])
    footer = [f"UTC: {summary['generatedAtUtc']}", f"Powered by <{ACTOR_STORE_URL}|Google Play & Apple Reviews Scraper>"]
    if remaining > 0:
        footer.insert(0, f"+{remaining} additional review(s) omitted")
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": " | ".join(footer)}]})
    return {"text": fallback, "blocks": blocks}


def format_discord_payload(summary: dict[str, Any]) -> dict[str, Any]:
    """构造 Discord Webhook Embed 双端差评告警载荷（存在版本崩溃回归时自动切换红色高亮）。"""
    total = summary["totalNewReviews"]
    gp = summary["byStore"]["google_play"]
    ios = summary["byStore"]["apple_app_store"]
    pain_text = ", ".join(f"`{k}` ({v})" for k, v in summary["painTags"].items()) or "None tagged"
    alerts = summary["regressionAlerts"]

    parts: list[str] = []
    if alerts:
        parts.append("**Version Crash Regression Alerts:**")
        parts.extend(f"- {line}" for line in _format_regression_lines(alerts))
        parts.append("")
    parts.append("**Top New Negative Reviews:**")
    parts.extend(f"- {_format_review_line(rev)}" for rev in summary["topReviews"])
    remaining = total - len(summary["topReviews"])
    if remaining > 0:
        parts.append(f"\n*...and {remaining} more new 1-3★ review(s).*")

    return {
        "content": f"App Store Churn Radar detected **{total}** new 1-3★ review(s) (Android: {gp}, iOS: {ios}).",
        "embeds": [
            {
                "title": f"App Store Churn & Crash Radar ({total} New · {summary['country']})",
                "url": ACTOR_STORE_URL,
                "color": 0xDC2626 if alerts else 0xF59E0B,
                "description": "\n".join(parts)[:3800],
                "fields": [
                    {
                        "name": "Store Breakdown",
                        "value": f"Android: {gp} | iOS: {ios} | Avg: {summary['avgRating']}★",
                        "inline": True,
                    },
                    {"name": "Pain Tags", "value": pain_text[:1024], "inline": True},
                ],
                "footer": {"text": f"Noctua Churn Radar · {summary['generatedAtUtc']}"},
            }
        ],
    }


def format_feishu_payload(summary: dict[str, Any]) -> dict[str, Any]:
    """构造飞书 / Lark 交互式卡片载荷（存在版本崩溃回归时自动切换红色紧急头部）。"""
    total = summary["totalNewReviews"]
    gp = summary["byStore"]["google_play"]
    ios = summary["byStore"]["apple_app_store"]
    pain_text = " / ".join(f"{k}: {v}" for k, v in summary["painTags"].items()) or "暂无痛点标签"
    alerts = summary["regressionAlerts"]

    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**双端分布：** Android {gp} 条 | iOS {ios} 条（均分 {summary['avgRating']}★ · {summary['country']}）\n"
                    f"**高频痛点（painTags）：** {pain_text}"
                ),
            },
        }
    ]

    if alerts:
        reg_md = "\n".join(f"- **{line}**" for line in _format_regression_lines(alerts))
        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": f"**版本崩溃回归告警：**\n{reg_md}"},
            }
        )

    review_lines = [f"{idx}. {_format_review_line(rev)}" for idx, rev in enumerate(summary["topReviews"], start=1)]
    remaining = total - len(summary["topReviews"])
    if remaining > 0:
        review_lines.append(f"\n*另有 {remaining} 条新增差评未展开，可在 Apify Dataset 导出完整明细。*")

    elements.append({"tag": "hr"})
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(review_lines)}})
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": f"增量去重 onlyNewReviews=true · {summary['generatedAtUtc']} · {ACTOR_STORE_URL}",
                }
            ],
        }
    )

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "red" if alerts else "orange",
                "title": {
                    "tag": "plain_text",
                    "content": (
                        f"双端差评与崩溃回归雷达：{total} 条新差评"
                        + (f"（含 {len(alerts)} 个版本回归！）" if alerts else "")
                    ),
                },
            },
            "elements": elements,
        },
    }


def format_dingtalk_payload(summary: dict[str, Any]) -> dict[str, Any]:
    """构造钉钉机器人 Markdown 双端差评与版本崩溃回归消息载荷。"""
    total = summary["totalNewReviews"]
    gp = summary["byStore"]["google_play"]
    ios = summary["byStore"]["apple_app_store"]
    pain_text = " / ".join(f"{k}: {v}" for k, v in summary["painTags"].items()) or "暂无痛点标签"
    alerts = summary["regressionAlerts"]

    lines = [
        f"### 双端应用商店差评雷达（{total} 条 1–3★ · {summary['country']}）",
        f"- **双端分布：** Android {gp} 条 | iOS {ios} 条（均分 {summary['avgRating']}★）",
        f"- **痛点标签汇总：** {pain_text}",
    ]
    if alerts:
        lines.append("\n#### 版本崩溃回归告警")
        lines.extend(f"- **{line}**" for line in _format_regression_lines(alerts))
    lines.append("\n---")
    lines.extend(f"- {_format_review_line(rev)}" for rev in summary["topReviews"])
    remaining = total - len(summary["topReviews"])
    if remaining > 0:
        lines.append(f"\n> 另有 {remaining} 条新增差评未展开。")
    lines.append(f"\n> 运行时间：{summary['generatedAtUtc']} · [查看数据源]({ACTOR_STORE_URL})")

    return {
        "msg_type": "markdown",
        "markdown": {
            "title": f"双端差评雷达：{total} 条新增 1-3★ 差评",
            "text": "\n".join(lines),
        },
    }


def format_webhook_payload(platform: str, summary: dict[str, Any]) -> dict[str, Any]:
    """按通道类型分发对应的原生 Webhook 格式化函数。"""
    if platform == "discord":
        return format_discord_payload(summary)
    if platform == "feishu":
        return format_feishu_payload(summary)
    if platform == "dingtalk":
        return format_dingtalk_payload(summary)
    return format_slack_payload(summary)


def _post_json(url: str, payload: dict[str, Any], *, timeout: int = 30) -> tuple[int, str]:
    """使用纯标准库发送 JSON POST 请求，返回状态码与响应文本。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "noctua-app-store-churn-radar/1.0",
        },
    )
    ctx = ssl.create_default_context() if url.lower().startswith("https://") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} 调用失败: {err_text}") from exc


def fetch_new_churn_reviews(
    *,
    apify_token: str,
    actor_payload: dict[str, Any],
    api_base: str = DEFAULT_APIFY_API_BASE,
    timeout: int = 180,
) -> list[dict[str, Any]]:
    """同步调用 Apify `kkhome/google-play-reviews-scraper` 并筛选新增差评记录。"""
    token = (apify_token or "").strip()
    if not token:
        raise ValueError("缺少 APIFY_TOKEN 环境变量，无法调用 Apify 数据引擎。")
    base = (api_base or DEFAULT_APIFY_API_BASE).rstrip("/")
    qs = urllib.parse.urlencode({"token": token, "memory": 256, "timeout": timeout})
    url = f"{base}/acts/{ACTOR_SLUG}/run-sync-get-dataset-items?{qs}"
    _, body = _post_json(url, actor_payload, timeout=timeout + 15)
    parsed = json.loads(body) if body.strip() else []
    return filter_new_negative_reviews(parsed, max_stars=int(actor_payload.get("maxStars", 3)))


def run_radar(
    *,
    apify_token: str,
    webhook_url: str,
    apps: list[str],
    webhook_platform: str = "auto",
    min_stars: int = 1,
    max_stars: int = 3,
    country: str = "us",
    lang: str = "en",
    pain_tag_filter: str = "any",
    keyword: str = "",
    monitor_key: str = "daily-churn-radar",
    include_app_details: bool = True,
    max_reviews: int = 100,
    crash_spike_threshold: int = 2,
    dry_run: bool = False,
    api_base: str = DEFAULT_APIFY_API_BASE,
    _allow_test_http: bool = False,
) -> dict[str, Any]:
    """执行完整双端差评监控、痛点聚合、版本崩溃检测与多通道推送管线（无新差评时严格静默）。"""
    if not apps:
        raise ValueError("请至少配置 1 个目标应用（TARGET_APPS，支持 Google Play 包名、Apple 数字 ID 或商店 URL）。")

    validated_webhook = webhook_url.strip()
    if not dry_run:
        if _allow_test_http:
            if not validated_webhook.startswith(("http://127.0.0.1:", "http://localhost:")):
                validated_webhook = validate_webhook_url(validated_webhook)
        else:
            validated_webhook = validate_webhook_url(validated_webhook)

    platform = detect_webhook_platform(validated_webhook, webhook_platform)
    actor_payload = build_actor_payload(
        apps=apps,
        min_stars=min_stars,
        max_stars=max_stars,
        country=country,
        lang=lang,
        pain_tag_filter=pain_tag_filter,
        keyword=keyword,
        monitor_key=monitor_key,
        include_app_details=include_app_details,
        max_reviews=max_reviews,
    )

    new_reviews = fetch_new_churn_reviews(
        apify_token=apify_token,
        actor_payload=actor_payload,
        api_base=api_base,
    )

    # 无新增差评时严格静默，绝不打扰团队群聊
    if not new_reviews:
        return {
            "status": "silent",
            "newReviewsCount": 0,
            "regressionAlertsCount": 0,
            "platform": platform,
            "notified": False,
        }

    summary = analyze_churn_reviews(
        new_reviews,
        crash_spike_threshold=crash_spike_threshold,
        country=actor_payload["country"],
    )
    webhook_payload = format_webhook_payload(platform, summary)

    if dry_run:
        return {
            "status": "dry_run",
            "newReviewsCount": len(new_reviews),
            "regressionAlertsCount": len(summary["regressionAlerts"]),
            "platform": platform,
            "notified": False,
            "summary": summary,
            "payload": webhook_payload,
        }

    http_status, _ = _post_json(validated_webhook, webhook_payload, timeout=30)
    return {
        "status": "notified",
        "newReviewsCount": len(new_reviews),
        "regressionAlertsCount": len(summary["regressionAlerts"]),
        "platform": platform,
        "httpStatus": http_status,
        "notified": True,
    }


def main() -> int:
    """命令行与 GitHub Actions 入口函数。"""
    apps = parse_target_apps(os.environ.get("TARGET_APPS", "com.spotify.music,324684580"))
    dry_run = _parse_bool(os.environ.get("DRY_RUN"), False)
    try:
        result = run_radar(
            apify_token=os.environ.get("APIFY_TOKEN", ""),
            webhook_url=os.environ.get("WEBHOOK_URL", ""),
            apps=apps,
            webhook_platform=os.environ.get("WEBHOOK_PLATFORM", "auto"),
            min_stars=_parse_int(os.environ.get("MIN_STARS"), 1, minimum=1, maximum=5),
            max_stars=_parse_int(os.environ.get("MAX_STARS"), 3, minimum=1, maximum=5),
            country=os.environ.get("COUNTRY", "us"),
            lang=os.environ.get("LANG", "en"),
            pain_tag_filter=os.environ.get("PAIN_TAG_FILTER", "any"),
            keyword=os.environ.get("KEYWORD", ""),
            monitor_key=os.environ.get("MONITOR_KEY", "daily-churn-radar"),
            include_app_details=_parse_bool(os.environ.get("INCLUDE_APP_DETAILS"), True),
            max_reviews=_parse_int(os.environ.get("MAX_REVIEWS"), 100, minimum=1, maximum=10000),
            crash_spike_threshold=_parse_int(os.environ.get("CRASH_SPIKE_THRESHOLD"), 2, minimum=1, maximum=100),
            dry_run=dry_run,
            api_base=os.environ.get("APIFY_API_BASE", DEFAULT_APIFY_API_BASE),
        )
    except Exception as exc:
        print(f"[ERROR] 双端差评雷达执行失败: {exc}", file=sys.stderr)
        return 1

    if result["status"] == "silent":
        print(f"[OK] 未检测到新增 1–3 星差评（监控应用: {', '.join(apps)}），已静默跳过推送。")
    elif result["status"] == "dry_run":
        print(
            f"[DRY_RUN] 检测到 {result['newReviewsCount']} 条新差评"
            f"（版本回归告警: {result['regressionAlertsCount']}，目标通道: {result['platform']}），预览载荷如下："
        )
        print(json.dumps(result["payload"], ensure_ascii=False, indent=2))
    else:
        print(
            f"[OK] 已向 {result['platform']} 推送 {result['newReviewsCount']} 条新差评告警"
            f"（版本回归: {result['regressionAlertsCount']}，HTTP {result['httpStatus']}）。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
