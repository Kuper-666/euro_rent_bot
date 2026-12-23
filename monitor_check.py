"""Read-only health & metrics check for @expat_rent_bot (never prints secrets)."""

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent / ".env"


def load_env(path: Path) -> dict[str, str]:
    env = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def redact(text: str, secrets: list[str]) -> str:
    out = text or ""
    for s in secrets:
        if s:
            out = out.replace(s, "<REDACTED>")
    return out


def fetch_json(url: str, headers: dict | None = None, timeout: int = 20):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def main():
    env = load_env(ENV_PATH)
    token = env.get("TELEGRAM_TOKEN", "")
    sb_url = env.get("SUPABASE_URL", "").rstrip("/")
    sb_key = env.get("SUPABASE_KEY", "")
    group_id = env.get("GROUP_ID", "")
    secrets = [token, sb_key]

    report: dict = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "alerts": [],
    }

    origin = "https://euro-rent-bot.onrender.com"
    try:
        _, raw = fetch_json(f"https://api.telegram.org/bot{token}/getMe")
        me = json.loads(raw).get("result", {})
        report["bot"] = {"ok": True, "username": me.get("username"), "id": me.get("id")}
    except Exception as e:
        report["bot"] = {"ok": False, "error": redact(str(e), secrets)}
        report["alerts"].append("Telegram getMe failed")

    try:
        _, raw = fetch_json(f"https://api.telegram.org/bot{token}/getWebhookInfo")
        info = json.loads(raw).get("result", {})
        wh_url = info.get("url", "")
        if wh_url:
            p = urllib.parse.urlparse(wh_url)
            origin = f"{p.scheme}://{p.netloc}"
        pending = info.get("pending_update_count", 0)
        last_err = redact(info.get("last_error_message") or "", secrets) or None
        report["webhook"] = {
            "url": redact(wh_url, secrets) or "(empty)",
            "pending_update_count": pending,
            "last_error_message": last_err,
            "last_error_date": info.get("last_error_date"),
        }
        if not wh_url:
            report["alerts"].append("Webhook URL is empty")
        if last_err:
            report["alerts"].append(f"Webhook error: {last_err}")
        if pending >= 10:
            report["alerts"].append(f"High pending_update_count: {pending}")
    except Exception as e:
        report["webhook"] = {"ok": False, "error": redact(str(e), secrets)}
        report["alerts"].append("Telegram getWebhookInfo failed")

    if group_id:
        try:
            q = urllib.parse.urlencode({"chat_id": group_id})
            _, raw = fetch_json(f"https://api.telegram.org/bot{token}/getChatMemberCount?{q}")
            report["group_member_count"] = json.loads(raw).get("result")
        except Exception as e:
            report["group_member_count_error"] = redact(str(e), secrets)

    try:
        status, body = fetch_json(f"{origin}/health", timeout=25)
        token_leaked = bool(token and token in body)
        parsed = json.loads(body)
        report["health"] = {
            "status_code": status,
            "ok": parsed.get("ok"),
            "token_leaked_in_response": token_leaked,
            "storage": parsed.get("checks", {}).get("storage"),
            "scheduler": parsed.get("checks", {}).get("scheduler"),
            "webhook_ok": parsed.get("checks", {}).get("webhook", {}).get("ok"),
            "webhook_url_matches": parsed.get("checks", {}).get("webhook", {}).get("url_matches_expected"),
        }
        if status != 200 or not parsed.get("ok"):
            report["alerts"].append(f"/health unhealthy (HTTP {status})")
        if token_leaked:
            report["alerts"].append("SECURITY: TELEGRAM_TOKEN is still exposed in /health response")
    except urllib.error.HTTPError as e:
        report["health"] = {"status_code": e.code, "ok": False}
        report["alerts"].append(f"/health returned HTTP {e.code}")
    except Exception as e:
        report["health"] = {"ok": False, "error": redact(str(e), secrets)}
        report["alerts"].append(f"/health unreachable: {redact(str(e), secrets)}")

    if sb_url and sb_key:
        hdrs = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}"}
        try:
            _, raw = fetch_json(
                f"{sb_url}/rest/v1/Users?select=user_id,source,total_checks,balance,vip,last_activity",
                headers=hdrs,
            )
            users = json.loads(raw)
            _, raw_checks = fetch_json(
                f"{sb_url}/rest/v1/UserChecks?select=id,created_at&limit=5000",
                headers=hdrs,
            )
            checks = json.loads(raw_checks)
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
            checks_24h = sum(1 for c in checks if (c.get("created_at") or "") >= cutoff)
            report["supabase"] = {
                "users_total": len(users),
                "vip_users": sum(1 for u in users if u.get("vip")),
                "total_checks_sum": sum(int(u.get("total_checks") or 0) for u in users),
                "user_checks_table_total": len(checks),
                "user_checks_last_24h": checks_24h,
            }
        except Exception as e:
            report["supabase"] = {"ok": False, "error": redact(str(e), secrets)}
            report["alerts"].append("Supabase read failed")

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
