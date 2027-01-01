"""双端应用商店（Google Play + Apple App Store）差评雷达离线单元测试套件。

全量覆盖：
1. Webhook URL HTTPS 与防私网/回环安全校验；
2. 双端差评痛点聚合（painTags）与版本崩溃回归（appVersion + crash_bug）检测；
3. Slack / Discord / 飞书 / 钉钉四通道告警格式化；
4. 空结果与旧评论（isNewReview=False）静默不推送校验；
5. 本地临时 HTTP 桩端到端离线运行（含 DRY_RUN）及工作流 YAML 完整性校验。
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

# 确保可直接导入同仓 scripts/run_radar.py
REPO_DIR = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_radar  # 动态路径加载差评雷达主脚本

SAMPLE_REVIEWS: list[dict[str, Any]] = [
    {
        "store": "google_play",
        "appId": "com.spotify.music",
        "appName": "Spotify: Music and Podcasts",
        "appVersion": "9.2.10.3040",
        "reviewId": "gp-rev-001",
        "rating": 1,
        "title": None,
        "text": "Keeps crashing immediately after updating to 9.2.10 and still billing my card!",
        "createdAt": "2026-12-31T14:20:00Z",
        "thumbsUp": 24,
        "painTags": ["crash_bug", "billing_subscription"],
        "isNewReview": True,
        "country": "us",
        "lang": "en",
    },
    {
        "store": "google_play",
        "appId": "com.spotify.music",
        "appName": "Spotify: Music and Podcasts",
        "appVersion": "9.2.10.3040",
        "reviewId": "gp-rev-002",
        "rating": 1,
        "title": None,
        "text": "App freezes and crashes on startup every time since the latest update.",
        "createdAt": "2026-12-31T16:10:00Z",
        "thumbsUp": 11,
        "painTags": ["crash_bug"],
        "isNewReview": True,
        "country": "us",
        "lang": "en",
    },
    {
        "store": "apple_app_store",
        "appId": "324684580",
        "appName": "Spotify - Music and Podcasts",
        "appVersion": "9.2.8",
        "reviewId": "ios-rev-003",
        "rating": 2,
        "title": "Cannot log in",
        "text": "Login loop asks for verification code repeatedly and support never replies.",
        "createdAt": "2026-12-31T18:05:00Z",
        "thumbsUp": 5,
        "painTags": ["login_auth", "customer_support"],
        "isNewReview": True,
        "country": "us",
        "lang": "en",
    },
]


def test_parse_target_apps_handles_mixed_ids_and_urls() -> None:
    """验证混合 Google Play 包名、Apple 数字 ID 与完整链接均可解析去重。"""
    raw = (
        "com.spotify.music, 324684580\n"
        "https://apps.apple.com/us/app/spotify/id324684580; com.spotify.music"
    )
    apps = run_radar.parse_target_apps(raw)
    assert apps == [
        "com.spotify.music",
        "324684580",
        "https://apps.apple.com/us/app/spotify/id324684580",
    ]


@pytest.mark.parametrize(
    "valid_url",
    [
        "https://hooks.slack.com/services/T123/B456/secret789",
        "https://discord.com/api/webhooks/123456/abcdef",
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc-123",
        "https://open.larksuite.com/open-apis/bot/v2/hook/abc-123",
        "https://oapi.dingtalk.com/robot/send?access_token=abc123",
    ],
)
def test_validate_webhook_url_accepts_safe_https(valid_url: str) -> None:
    """验证四大平台标准 HTTPS Webhook URL 通过校验。"""
    assert run_radar.validate_webhook_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://open.feishu.cn/open-apis/bot/v2/hook/123",
        "ftp://example.com/hook",
        "https://localhost/hook",
        "https://127.0.0.1:8080/hook",
        "https://172.16.0.5/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://admin:secret@hooks.slack.com/services/1/2/3",
        "https://printer.local/hook",
    ],
)
def test_validate_webhook_url_rejects_unsafe_urls(bad_url: str) -> None:
    """验证非 HTTPS、含账密与本地/私网地址均被安全拦截。"""
    with pytest.raises(ValueError):
        run_radar.validate_webhook_url(bad_url)


def test_analyze_churn_reviews_detects_pain_tags_and_version_regression() -> None:
    """验证双端计数、painTags 统计以及版本崩溃回归检测准确无误报。"""
    summary = run_radar.analyze_churn_reviews(SAMPLE_REVIEWS, crash_spike_threshold=2, country="us")
    assert summary["totalNewReviews"] == 3
    assert summary["byStore"] == {"google_play": 2, "apple_app_store": 1}
    assert summary["painTags"]["crash_bug"] == 2
    assert summary["painTags"]["billing_subscription"] == 1
    assert summary["painTags"]["login_auth"] == 1

    # 9.2.10.3040 出现 2 次 crash_bug，应精准命中版本回归；iOS 9.2.8 无 crash_bug 不应误报
    alerts = summary["regressionAlerts"]
    assert len(alerts) == 1
    assert alerts[0]["appVersion"] == "9.2.10.3040"
    assert alerts[0]["crashReports"] == 2
    assert alerts[0]["crashRatePct"] == 100.0


def test_four_channel_payload_formatting_with_regression_alerts() -> None:
    """验证 Slack / Discord / 飞书 / 钉钉四通道载荷均准确渲染 painTags 与版本崩溃回归告警。"""
    summary = run_radar.analyze_churn_reviews(SAMPLE_REVIEWS, crash_spike_threshold=2, country="us")

    # 1. Slack Block Kit 校验
    slack_payload = run_radar.format_webhook_payload("slack", summary)
    assert "blocks" in slack_payload
    slack_text = json.dumps(slack_payload, ensure_ascii=False)
    assert "Version Crash Regression Alerts" in slack_text
    assert "9.2.10.3040" in slack_text
    assert "crash_bug" in slack_text
    assert "Android: 2 | iOS: 1" in slack_text

    # 2. Discord Embeds 校验（存在回归告警时颜色自动切换为红色 0xDC2626）
    discord_payload = run_radar.format_webhook_payload("discord", summary)
    assert discord_payload["embeds"][0]["color"] == 0xDC2626
    assert "REGRESSION [Android]" in discord_payload["embeds"][0]["description"]

    # 3. 飞书 Interactive 卡片校验（存在回归告警时头部模板自动切换为 red）
    feishu_payload = run_radar.format_webhook_payload("feishu", summary)
    assert feishu_payload["msg_type"] == "interactive"
    assert feishu_payload["card"]["header"]["template"] == "red"
    feishu_dump = json.dumps(feishu_payload, ensure_ascii=False)
    assert "版本崩溃回归告警" in feishu_dump
    assert "billing_subscription" in feishu_dump

    # 4. 钉钉 Markdown 校验
    dingtalk_payload = run_radar.format_webhook_payload("dingtalk", summary)
    assert dingtalk_payload["msg_type"] == "markdown"
    assert "版本崩溃回归告警" in dingtalk_payload["markdown"]["text"]
    assert "9.2.10.3040" in dingtalk_payload["markdown"]["text"]


def test_filter_new_negative_reviews_skips_old_and_high_star() -> None:
    """验证旧评论（isNewReview=False）、高星好评（rating>3）与重复 reviewId 均被过滤。"""
    raw = [
        {**SAMPLE_REVIEWS[0], "isNewReview": False},
        {**SAMPLE_REVIEWS[0], "reviewId": "gp-high-5", "rating": 5},
        SAMPLE_REVIEWS[2],
        SAMPLE_REVIEWS[2],
    ]
    filtered = run_radar.filter_new_negative_reviews(raw, max_stars=3)
    assert len(filtered) == 1
    assert filtered[0]["reviewId"] == "ios-rev-003"


def test_end_to_end_mock_apify_silent_and_four_webhooks() -> None:
    """端到端离线 Mock 测试：验证空结果静默、非空双端差评四通道推送及 DRY_RUN 零请求。"""
    apify_requests: list[dict[str, Any]] = []
    webhook_requests: list[dict[str, Any]] = []
    mock_state: dict[str, Any] = {"items": []}

    class _MockHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # 覆盖标准库 HTTP POST 回调方法
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            if "/acts/kkhome~google-play-reviews-scraper/run-sync-get-dataset-items" in self.path:
                apify_requests.append({"path": self.path, "body": body})
                out = json.dumps(mock_state["items"]).encode("utf-8")
            elif self.path.startswith("/webhook/"):
                webhook_requests.append({"path": self.path, "body": body})
                out = json.dumps({"ok": True}).encode("utf-8")
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    srv = HTTPServer(("127.0.0.1", 0), _MockHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base_api = f"http://127.0.0.1:{port}/v2"
        hook_url = f"http://127.0.0.1:{port}/webhook/radar"

        # 1. 空结果 -> 严格静默，不触发任何 Webhook POST
        mock_state["items"] = []
        res_empty = run_radar.run_radar(
            apify_token="mock_token",
            webhook_url=hook_url,
            apps=["com.spotify.music", "324684580"],
            webhook_platform="slack",
            api_base=base_api,
            _allow_test_http=True,
        )
        assert res_empty["status"] == "silent"
        assert res_empty["notified"] is False
        assert len(webhook_requests) == 0
        assert apify_requests[-1]["body"]["onlyNewReviews"] is True
        assert apify_requests[-1]["body"]["maxStars"] == 3
        assert apify_requests[-1]["body"]["apps"] == ["com.spotify.music", "324684580"]

        # 2. 仅有旧差评或 5 星好评 -> 同样静默不推送
        mock_state["items"] = [
            {**SAMPLE_REVIEWS[0], "isNewReview": False},
            {**SAMPLE_REVIEWS[2], "rating": 5},
        ]
        res_no_new = run_radar.run_radar(
            apify_token="mock_token",
            webhook_url=hook_url,
            apps=["com.spotify.music"],
            webhook_platform="feishu",
            api_base=base_api,
            _allow_test_http=True,
        )
        assert res_no_new["status"] == "silent"
        assert len(webhook_requests) == 0

        # 3. 双端新增差评 + 版本崩溃回归 -> 四通道依次真实接收推送
        mock_state["items"] = SAMPLE_REVIEWS
        for plat in ("slack", "discord", "feishu", "dingtalk"):
            res = run_radar.run_radar(
                apify_token="mock_token",
                webhook_url=hook_url,
                apps=["com.spotify.music", "324684580"],
                webhook_platform=plat,
                api_base=base_api,
                _allow_test_http=True,
            )
            assert res["status"] == "notified"
            assert res["notified"] is True
            assert res["newReviewsCount"] == 3
            assert res["regressionAlertsCount"] == 1
            assert res["platform"] == plat

        assert len(webhook_requests) == 4
        assert "blocks" in webhook_requests[0]["body"]
        assert "embeds" in webhook_requests[1]["body"]
        assert webhook_requests[2]["body"]["msg_type"] == "interactive"
        assert webhook_requests[3]["body"]["msg_type"] == "markdown"

        # 4. DRY_RUN 模式 -> 输出预览但不发送 HTTP 请求
        before = len(webhook_requests)
        res_dry = run_radar.run_radar(
            apify_token="mock_token",
            webhook_url="",
            apps=["com.spotify.music", "324684580"],
            webhook_platform="feishu",
            dry_run=True,
            api_base=base_api,
        )
        assert res_dry["status"] == "dry_run"
        assert res_dry["notified"] is False
        assert res_dry["regressionAlertsCount"] == 1
        assert len(webhook_requests) == before
    finally:
        srv.shutdown()
        srv.server_close()


def test_workflow_yaml_and_repo_files_integrity() -> None:
    """验证 GitHub Actions 工作流、.env.example、LICENSE 与 README 锚点齐全。"""
    wf = (REPO_DIR / ".github" / "workflows" / "daily-churn-radar.yml").read_text(encoding="utf-8")
    assert "schedule:" in wf
    assert "workflow_dispatch:" in wf
    assert "secrets.APIFY_TOKEN" in wf
    assert "secrets.WEBHOOK_URL" in wf
    assert "python3 scripts/run_radar.py" in wf

    readme = (REPO_DIR / "README.md").read_text(encoding="utf-8")
    assert "APIFY_AFFILIATE_ANCHOR" in readme
    assert "3 preview reviews" in readme
    assert "kkhome/google-play-reviews-scraper" in readme
    assert (REPO_DIR / "LICENSE").exists()
    assert (REPO_DIR / ".env.example").exists()


def test_cli_rejects_insecure_http_webhook() -> None:
    """验证命令行入口在收到非 HTTPS Webhook 地址时立即拒绝并返回非零退出码。"""
    env = dict(os.environ)
    env.update(
        {
            "APIFY_TOKEN": "mock_token",
            "WEBHOOK_URL": "http://open.feishu.cn/open-apis/bot/v2/hook/test",
            "TARGET_APPS": "com.spotify.music,324684580",
            "DRY_RUN": "false",
        }
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "run_radar.py")],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 1
    assert "https://" in proc.stderr
