"""免费通知渠道。全部为国内可直连、个人可免费使用的服务：

| 渠道 | 费用 | 配置 |
|---|---|---|
| 站内通知 | 免费 | 无需配置，始终开启 |
| 飞书群机器人 | 免费 | 群设置 → 机器人 → 自定义机器人 → 复制 webhook |
| 钉钉群机器人 | 免费 | 群设置 → 智能群助手 → 自定义机器人（安全设置选“自定义关键词”，填“行情”） |
| 企业微信群机器人 | 免费 | 群聊 → 添加群机器人 → 复制 webhook |
| Bark（iOS） | 免费 | App Store 安装 Bark，复制推送 key |
| PushPlus（微信） | 免费额度 | pushplus.plus 微信扫码登录获取 token |
| Server酱（微信） | 免费 5 条/天 | sct.ftqq.com 获取 SendKey |
| 邮件 SMTP | 免费 | QQ/163 邮箱开启 SMTP 并获取授权码 |
"""
from __future__ import annotations

import json
import smtplib
from email.mime.text import MIMEText
from email.utils import formataddr

import httpx

from ..db import get_db

CHANNEL_KINDS = {
    "feishu": {"name": "飞书群机器人", "fields": ["webhook"]},
    "dingtalk": {"name": "钉钉群机器人", "fields": ["webhook"]},
    "wecom": {"name": "企业微信群机器人", "fields": ["webhook"]},
    "bark": {"name": "Bark (iOS)", "fields": ["key", "server"]},
    "pushplus": {"name": "PushPlus 微信", "fields": ["token"]},
    "serverchan": {"name": "Server酱", "fields": ["sendkey"]},
    "email": {"name": "邮件 SMTP", "fields": ["host", "port", "user", "password", "to"]},
}
SECRET_FIELDS = {"webhook", "key", "token", "sendkey", "password"}


def mask(cfg: dict) -> dict:
    out = {}
    for k, v in cfg.items():
        s = str(v)
        out[k] = (s[:6] + "****" + s[-4:] if len(s) > 12 else "****") if k in SECRET_FIELDS and s else v
    return out


def send_one(kind: str, cfg: dict, title: str, body: str, timeout: float = 8) -> None:
    text = f"【A-Share Quant AI · 行情提醒】{title}\n{body}"
    with httpx.Client(timeout=timeout) as c:
        if kind == "feishu":
            r = c.post(cfg["webhook"], json={"msg_type": "text", "content": {"text": text}})
        elif kind == "dingtalk":
            r = c.post(cfg["webhook"], json={"msgtype": "text", "text": {"content": text}})
        elif kind == "wecom":
            r = c.post(cfg["webhook"], json={"msgtype": "text", "text": {"content": text}})
        elif kind == "bark":
            server = (cfg.get("server") or "https://api.day.app").rstrip("/")
            r = c.post(f"{server}/{cfg['key']}", json={"title": title, "body": body, "group": "A-Share Quant AI"})
        elif kind == "pushplus":
            r = c.post("https://www.pushplus.plus/send", json={"token": cfg["token"], "title": title, "content": body.replace("\n", "<br>")})
        elif kind == "serverchan":
            r = c.post(f"https://sctapi.ftqq.com/{cfg['sendkey']}.send", data={"title": title, "desp": body})
        elif kind == "email":
            msg = MIMEText(body, "plain", "utf-8")
            msg["Subject"] = f"[A-Share Quant AI] {title}"
            msg["From"] = formataddr(("A-Share Quant AI", cfg["user"]))
            msg["To"] = cfg["to"]
            with smtplib.SMTP_SSL(cfg["host"], int(cfg.get("port") or 465), timeout=timeout) as s:
                s.login(cfg["user"], cfg["password"])
                s.sendmail(cfg["user"], [cfg["to"]], msg.as_string())
            return
        else:
            raise ValueError(f"未知渠道 {kind}")
    r.raise_for_status()
    try:
        j = r.json()
    except ValueError:
        return
    code = j.get("code", j.get("errcode", j.get("StatusCode", 0)))
    if code not in (0, 200, None) and str(code) not in ("0", "200"):
        raise RuntimeError(f"渠道返回错误：{json.dumps(j, ensure_ascii=False)[:200]}")


def list_channels(masked: bool = True) -> list[dict]:
    rows = get_db().query_dicts("SELECT id, kind, name, config, enabled FROM notify_channel ORDER BY id")
    for r in rows:
        cfg = json.loads(r["config"]) if isinstance(r["config"], str) else (r["config"] or {})
        r["config"] = mask(cfg) if masked else cfg
        r["kind_name"] = CHANNEL_KINDS.get(r["kind"], {}).get("name", r["kind"])
    return rows


def broadcast(title: str, body: str) -> list[str]:
    """发送到所有启用的渠道，返回送达结果描述。单个渠道失败不影响其他渠道。"""
    results = ["站内"]
    for ch in list_channels(masked=False):
        if not ch["enabled"]:
            continue
        try:
            send_one(ch["kind"], ch["config"], title, body)
            results.append(f"{ch['kind_name']}✓")
        except Exception as e:  # noqa: BLE001
            results.append(f"{ch['kind_name']}✗({str(e)[:60]})")
    return results
