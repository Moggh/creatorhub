"""消息通知推送模块（支持 Bark / 钉钉 / 飞书 / Telegram）。

每个渠道 config 字段:
  bark:     {"key": "设备key", "server": "https://api.day.app"(可选)}
  dingtalk: {"webhook": "https://oapi.dingtalk.com/robot/send?access_token=xxx",
             "secret": "加签密钥"(可选), "keyword": "关键词"(可选)}
  feishu:   {"webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/xxx",
             "secret": "签名校验密钥"(可选), "keyword": "关键词"(可选)}
            或自建应用机器人:
            {"app_id": "cli_xxx", "app_secret": "xxx",
             "receive_id": "ou_xxx / oc_xxx(可选,留空自动发到机器人所在群)",
             "receive_id_type": "open_id | chat_id | user_id | email"(可选)}
  telegram: {"bot_token": "xxx", "chat_id": "xxx", "api_base": "https://api.telegram.org"(可选)}
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
from typing import Dict, List, Tuple

import httpx

TIMEOUT = 12.0


async def _send_bark(cfg: dict, title: str, text: str) -> Tuple[bool, str]:
    key = (cfg.get("key") or "").strip()
    if not key:
        return False, "缺少 bark key"
    server = (cfg.get("server") or "https://api.day.app").rstrip("/")
    url = f"{server}/{key}/{urllib.parse.quote(title)}/{urllib.parse.quote(text)}"
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as c:
        r = await c.get(url, params={"group": "douyin-monitor"})
        return (r.status_code == 200), f"HTTP {r.status_code}"


async def _send_dingtalk(cfg: dict, title: str, text: str) -> Tuple[bool, str]:
    webhook = (cfg.get("webhook") or "").strip()
    if not webhook:
        return False, "缺少 webhook"
    secret = (cfg.get("secret") or "").strip()
    keyword = (cfg.get("keyword") or "").strip()
    if secret:
        ts = str(round(time.time() * 1000))
        sign = base64.b64encode(hmac.new(
            secret.encode(), f"{ts}\n{secret}".encode(), hashlib.sha256).digest())
        webhook += f"&timestamp={ts}&sign={urllib.parse.quote_plus(sign)}"
    content = f"{keyword} {title}\n{text}".strip()
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as c:
        r = await c.post(webhook, json={"msgtype": "text", "text": {"content": content}})
        try:
            ok = r.json().get("errcode", -1) == 0
        except Exception:
            ok = False
        return ok, r.text[:120]


def _build_feishu_card(title: str, text: str, keyword: str = "") -> Tuple[str, Dict[str, object]]:
    card_title = (title or "CreatorHub 通知").strip()
    if keyword and keyword not in card_title and keyword not in (text or ""):
        card_title = f"[{keyword}] {card_title}"
    template = "blue"
    if "博主新评论" in card_title:
        template = "turquoise"
    elif any(w in card_title for w in ("失效", "异常", "预警", "失败")):
        template = "orange"
    card: Dict[str, object] = {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": card_title[:100]},
        },
        "elements": [
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": (text or card_title)[:4000]},
            }
        ],
    }
    return card_title, card


def _infer_feishu_receive_id_type(receive_id: str, explicit: str = "") -> str:
    val = (explicit or "").strip().lower()
    if val in {"open_id", "user_id", "union_id", "email", "chat_id"}:
        return val
    rid = (receive_id or "").strip()
    if rid.startswith("oc_"):
        return "chat_id"
    if rid.startswith("ou_"):
        return "open_id"
    if rid.startswith("on_"):
        return "union_id"
    if "@" in rid:
        return "email"
    return "user_id"


async def _send_feishu_app(cfg: dict, title: str, text: str) -> Tuple[bool, str]:
    app_id = (cfg.get("app_id") or "").strip()
    app_secret = (cfg.get("app_secret") or "").strip()
    if not app_id or not app_secret:
        return False, "缺少飞书 app_id 或 app_secret"
    api_base = (cfg.get("api_base") or "https://open.feishu.cn").rstrip("/")
    keyword = (cfg.get("keyword") or "").strip()
    _, card = _build_feishu_card(title, text, keyword)
    explicit_type = (cfg.get("receive_id_type") or "").strip()
    raw_targets = (
        cfg.get("receive_id")
        or cfg.get("chat_id")
        or cfg.get("open_id")
        or ""
    )
    targets: List[Tuple[str, str]] = []
    if isinstance(raw_targets, list):
        items = [str(x).strip() for x in raw_targets if str(x).strip()]
    else:
        items = [x.strip() for x in str(raw_targets).replace("，", ",").split(",") if x.strip()]
    for rid in items:
        targets.append((rid, _infer_feishu_receive_id_type(rid, explicit_type)))

    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as c:
        tok_resp = await c.post(
            f"{api_base}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
        try:
            tok_data = tok_resp.json()
        except Exception:
            return False, f"获取飞书 token 失败: HTTP {tok_resp.status_code}"
        token = (tok_data.get("tenant_access_token") or "").strip()
        if not token or tok_data.get("code", -1) != 0:
            return False, f"获取飞书 token 失败: {tok_resp.text[:140]}"

        headers = {"Authorization": f"Bearer {token}"}
        if not targets:
            chat_resp = await c.get(
                f"{api_base}/open-apis/im/v1/chats",
                params={"page_size": 20},
                headers=headers,
            )
            try:
                chat_items = ((chat_resp.json().get("data") or {}).get("items") or [])
            except Exception:
                chat_items = []
            for item in chat_items:
                cid = str(item.get("chat_id") or "").strip()
                if cid:
                    targets.append((cid, "chat_id"))
            if not targets:
                return (
                    False,
                    "机器人尚未加入任何群聊且未填 receive_id：请在飞书把机器人拉进群聊，或在配置中填写个人 open_id (ou_...) / 群 chat_id (oc_...)",
                )

        content_str = json.dumps(card, ensure_ascii=False)
        ok_count = 0
        last_detail = ""
        for rid, rtype in targets:
            r = await c.post(
                f"{api_base}/open-apis/im/v1/messages",
                params={"receive_id_type": rtype},
                headers=headers,
                json={
                    "receive_id": rid,
                    "msg_type": "interactive",
                    "content": content_str,
                },
            )
            last_detail = r.text[:160]
            try:
                body = r.json()
                if r.status_code == 200 and body.get("code") == 0:
                    ok_count += 1
            except Exception:
                pass
        if ok_count == len(targets):
            return True, f"已发送至 {ok_count} 个飞书会话"
        if ok_count > 0:
            return True, f"部分成功({ok_count}/{len(targets)}): {last_detail}"
        return False, last_detail or "飞书消息发送失败"


async def _send_feishu(cfg: dict, title: str, text: str) -> Tuple[bool, str]:
    webhook = (cfg.get("webhook") or "").strip()
    if not webhook:
        if (cfg.get("app_id") or "").strip() or (cfg.get("app_secret") or "").strip():
            return await _send_feishu_app(cfg, title, text)
        return False, "缺少飞书 webhook 或自建应用 app_id / app_secret"
    secret = (cfg.get("secret") or "").strip()
    keyword = (cfg.get("keyword") or "").strip()
    _, card = _build_feishu_card(title, text, keyword)
    payload: Dict[str, object] = {
        "msg_type": "interactive",
        "card": card,
    }
    if secret:
        ts = str(int(time.time()))
        string_to_sign = f"{ts}\n{secret}"
        sign = base64.b64encode(
            hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
        ).decode("utf-8")
        payload["timestamp"] = ts
        payload["sign"] = sign
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as c:
        r = await c.post(webhook, json=payload)
        try:
            data = r.json()
            ok = r.status_code == 200 and (
                data.get("code") == 0 or data.get("StatusCode") == 0
            )
        except Exception:
            ok = False
        return ok, r.text[:160]


async def _send_telegram(cfg: dict, title: str, text: str) -> Tuple[bool, str]:
    token = (cfg.get("bot_token") or "").strip()
    chat_id = (cfg.get("chat_id") or "").strip()
    if not token or not chat_id:
        return False, "缺少 bot_token / chat_id"
    api = (cfg.get("api_base") or "https://api.telegram.org").rstrip("/")
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as c:
        r = await c.post(f"{api}/bot{token}/sendMessage",
                         json={"chat_id": chat_id, "text": f"{title}\n{text}",
                               "disable_web_page_preview": True})
        return (r.status_code == 200), f"HTTP {r.status_code} {r.text[:80]}"


_SENDERS = {
    "bark": _send_bark,
    "dingtalk": _send_dingtalk,
    "feishu": _send_feishu,
    "telegram": _send_telegram,
}
CHANNEL_TYPES = tuple(_SENDERS.keys())


async def send_one(ch_type: str, config: dict, title: str, text: str) -> Tuple[bool, str]:
    fn = _SENDERS.get(ch_type)
    if not fn:
        return False, f"未知渠道类型: {ch_type}"
    try:
        return await fn(config, title, text)
    except Exception as e:
        return False, repr(e)


async def notify_all(channels: List[dict], title: str, text: str):
    """channels: [{type, config(dict)} ...]。逐个发送,失败不影响其它。"""
    for ch in channels:
        await send_one(ch["type"], ch.get("config") or {}, title, text)
