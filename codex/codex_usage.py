#!/usr/bin/env python3
"""tokens: Codex and Claude Code usage limits with local token history."""

import argparse
import datetime as dt
import glob
import json
import math
import os
import shutil
import subprocess
import sys
import time

# Network, hashing and thread modules are imported only where needed, so the
# usual cached run does not pay for them.

__version__ = "1.1.0"

AUTH_PATH = os.path.expanduser("~/.codex/auth.json")
SESSIONS_DIR = os.path.expanduser("~/.codex/sessions")
CLAUDE_DIR = os.path.expanduser(os.getenv("CLAUDE_CONFIG_DIR") or "~/.claude")
CLAUDE_CONFIG = os.path.join(
    CLAUDE_DIR if os.getenv("CLAUDE_CONFIG_DIR") else os.path.expanduser("~"),
    ".claude.json",
)
CODEX_USAGE_URLS = (
    "https://chatgpt.com/backend-api/wham/usage",
    "https://chatgpt.com/backend-api/api/codex/usage",
)


def cache_location(name):
    # Resolved per call so a changed HOME (as in the tests) is respected.
    return os.path.join(os.path.expanduser("~/.cache/codex-usage"), name)


def fmt_int(value):
    return f"{int(round(value)):,}".replace(",", ".")


def short_duration(seconds):
    """The two largest units, e.g. 4d 14h or 3h 47m."""
    seconds = max(0, int(seconds))
    days, hours, minutes = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def label_seconds(label):
    """Seconds of a window label such as 5h or 7d, for sorting."""
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    try:
        return int(label[:-1]) * units[label[-1]]
    except (ValueError, KeyError, IndexError, TypeError):
        return float("inf")


def plan_name(value):
    """Readable plan name, e.g. pro -> Pro, claude_team -> Team."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip().lower()
    for prefix in ("claude_", "chatgpt_"):
        if value.startswith(prefix):
            value = value[len(prefix):]
    return " ".join(part.capitalize() for part in value.replace("-", "_").split("_") if part)


def quota_bar(percent, width=30):
    if percent is None:
        return "[" + "?" * width + "]"

    percent = max(0.0, min(100.0, float(percent)))
    filled = round(width * percent / 100.0)
    return "[" + "█" * filled + "░" * (width - filled) + "]"


def get_header(headers, name):
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def as_float(value):
    try:
        return float(value)
    except Exception:
        return None


def as_int(value):
    try:
        return int(float(value))
    except Exception:
        return None


def first_value(mapping, *keys):
    if not isinstance(mapping, dict):
        return None

    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]

    return None


def reset_seconds(value):
    direct = as_int(value)
    if direct is None:
        return None

    # `reset_at` is an epoch timestamp, while `reset_after_seconds` is a
    # duration. The caller handles the two forms separately.
    return direct


def parse_usage_window(window):
    if not isinstance(window, dict):
        return None, None

    used_percent = as_float(first_value(window, "used_percent", "usedPercent"))

    reset_after = reset_seconds(
        first_value(window, "reset_after_seconds", "resetAfterSeconds")
    )
    if reset_after is not None:
        return used_percent, max(0, reset_after)

    reset_at = first_value(window, "reset_at", "resetAt")
    if reset_at is None:
        reset_at = first_value(window, "resets_at", "resetsAt")
    reset_at = reset_seconds(reset_at)
    if reset_at is not None:
        return used_percent, max(0, reset_at - int(time.time()))

    return used_percent, None


def window_seconds(window):
    seconds = first_value(
        window,
        "limit_window_seconds",
        "window_seconds",
        "windowSeconds",
    )
    seconds = as_int(seconds)
    if seconds is not None:
        return seconds

    minutes = first_value(window, "window_minutes", "windowMinutes")
    minutes = as_int(minutes)
    return minutes * 60 if minutes is not None else None


def window_label(seconds):
    if seconds is None:
        return None

    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def parse_quota_payload(body, headers):
    header_quotas = {
        "5h": (
            as_float(get_header(headers, "x-codex-primary-used-percent")),
            as_int(
                get_header(headers, "x-codex-primary-reset-after-seconds")
            ),
        ),
        "7d": (
            as_float(get_header(headers, "x-codex-secondary-used-percent")),
            as_int(
                get_header(headers, "x-codex-secondary-reset-after-seconds")
            ),
        ),
    }

    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (TypeError, ValueError):
        return header_quotas

    if not isinstance(payload, dict):
        return header_quotas

    # Current Codex uses `rate_limit`; tolerate the camelCase and plural forms
    # used by older/proxy responses as well.
    rate_limit = first_value(
        payload,
        "rate_limit",
        "rateLimit",
        "rate_limits",
        "rateLimits",
    )
    if not isinstance(rate_limit, dict):
        return header_quotas

    windows = (
        ("primary_window", "primaryWindow", "primary"),
        ("secondary_window", "secondaryWindow", "secondary"),
    )
    body_quotas = {}

    for index, keys in enumerate(windows):
        window = first_value(rate_limit, *keys)
        if not isinstance(window, dict):
            continue

        used, reset = parse_usage_window(window)
        label = window_label(window_seconds(window))
        if label is None:
            # Older responses did not expose the window length. Preserve the
            # historical primary=5h / secondary=7d mapping only as fallback.
            label = "5h" if index == 0 else "7d"

        body_quotas[label] = (used, reset)

    # A response body with windows is authoritative. In particular, a plan
    # may expose only one 7d window and set the other window to null.
    return body_quotas if body_quotas else header_quotas


def finite_number(value):
    if isinstance(value, bool):
        return None
    number = as_float(value)
    return number if number is not None and math.isfinite(number) else None


def positive_number(value):
    number = finite_number(value)
    if number is None or number <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return number


def credit_reference(balance, account_id, cache_path):
    """Track the highest observed balance separately for each account."""
    if not account_id:
        return None
    import hashlib
    key = hashlib.sha256(str(account_id).encode()).hexdigest()
    saved = read_json(cache_path)
    previous = finite_number(saved.get(key))
    reference = max(balance, previous or 0)
    saved[key] = reference
    if save_json(cache_path, saved):
        return reference


def save_json(cache_path, saved):
    directory = os.path.dirname(os.path.abspath(cache_path))
    temporary = None
    try:
        import tempfile
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as handle:
            temporary = handle.name
            json.dump(saved, handle, separators=(",", ":"))
        os.replace(temporary, cache_path)
    except OSError:
        return None
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return True


def print_credits(body, total=None, cache_path=None, width=80):
    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (TypeError, ValueError):
        payload = None
    credits = payload.get("credits") if isinstance(payload, dict) else None
    if not isinstance(credits, dict):
        print("Codex credits · not provided")
        return
    if credits.get("unlimited") is True:
        print("Codex credits · unlimited")
        return
    balance = finite_number(credits.get("balance"))
    if balance is None:
        if first_value(credits, "has_credits", "hasCredits") is False:
            balance = 0.0
        else:
            print("Codex credits · not provided")
            return
    reference = total
    if reference is None:
        cache_path = cache_path or cache_location("credits.json")
        reference = credit_reference(max(0, balance), payload.get("account_id"), cache_path)
    if reference is not None and reference > 0:
        percent = max(0.0, min(100.0, (1 - balance / reference) * 100))
        label = f"Codex {balance:,.2f} credits remaining"
        detail = f"{percent:.1f}% used"
        if width >= len(label) + len(detail) + 34:
            print(f"{label} {quota_bar(percent)} {detail}")
        elif width >= len(label) + len(detail) + 3:
            print(f"{label} · {detail}")
        else:
            print(f"Codex · {balance:,.2f} credits\n{detail}")
    else:
        print(f"Codex · {balance:,.2f} credits remaining\npercentage unavailable")


def read_auth():
    if not os.path.exists(AUTH_PATH):
        raise RuntimeError("Missing ~/.codex/auth.json. Run: codex login")

    with open(AUTH_PATH, "r", encoding="utf-8") as handle:
        auth = json.load(handle)

    tokens = first_value(auth, "tokens") or {}
    if not isinstance(auth, dict) or not isinstance(tokens, dict):
        raise RuntimeError("Invalid Codex login")

    access_token = (
        tokens.get("access_token")
        or auth.get("access_token")
        or auth.get("token")
    )

    account_id = (
        tokens.get("account_id")
        or auth.get("account_id")
        or auth.get("chatgpt_account_id")
        or auth.get("last_openai_account_id")
    )

    if not access_token:
        raise RuntimeError("No access token found in ~/.codex/auth.json. Run: codex login")

    return access_token, account_id


def auth_headers(access_token, account_id):
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "User-Agent": "codex-cli",
    }

    if account_id:
        headers["ChatGPT-Account-Id"] = account_id

    return headers


def fetch_codex_usage():
    import urllib.request

    access_token, account_id = read_auth()

    for url in CODEX_USAGE_URLS:
        request = urllib.request.Request(
            url,
            headers=auth_headers(access_token, account_id),
            method="GET",
        )

        try:
            with urllib.request.urlopen(request, timeout=6) as response:
                body = response.read().decode("utf-8", errors="replace")
                return response.status, dict(response.headers), body

        except (OSError, ValueError):
            continue
    return "failed", {}, None


def parse_time(value):
    if not value:
        return None

    if isinstance(value, (int, float)):
        try:
            return dt.datetime.fromtimestamp(value)
        except Exception:
            return None

    if isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed
        except Exception:
            return None

    return None


def event_time(obj, path):
    candidates = [
        obj.get("timestamp"),
        obj.get("ts"),
        obj.get("time"),
        obj.get("created_at"),
    ]

    payload = obj.get("payload")
    if isinstance(payload, dict):
        candidates.extend(
            [
                payload.get("timestamp"),
                payload.get("ts"),
                payload.get("time"),
                payload.get("created_at"),
            ]
        )

        info = payload.get("info")
        if isinstance(info, dict):
            candidates.extend(
                [
                    info.get("timestamp"),
                    info.get("ts"),
                    info.get("time"),
                    info.get("created_at"),
                ]
            )

    for candidate in candidates:
        parsed = parse_time(candidate)
        if parsed:
            return parsed

    try:
        return dt.datetime.fromtimestamp(os.path.getmtime(path))
    except Exception:
        return dt.datetime.now()


def token_total_from_usage(usage):
    if isinstance(usage, (int, float)):
        return int(usage)

    if not isinstance(usage, dict):
        return None

    for key in [
        "total_tokens",
        "total",
        "tokens",
        "total_token_count",
        "total_tokens_count",
    ]:
        if key in usage:
            try:
                return int(usage[key])
            except Exception:
                pass

    total = 0
    found = False

    for key, value in usage.items():
        if isinstance(value, (int, float)) and "token" in key.lower():
            total += int(value)
            found = True

    return total if found else None


def extract_token_count(obj):
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return None

    if payload.get("type") != "token_count":
        return None

    info = payload.get("info")
    if not isinstance(info, dict):
        info = payload

    usage = (
        info.get("total_token_usage")
        or info.get("token_usage")
        or info.get("usage")
    )

    return token_total_from_usage(usage)


def empty_stats(days):
    today = dt.date.today()
    return {
        "all_time": 0,
        "daily": {today - dt.timedelta(days=i): 0 for i in reversed(range(days))},
    }


def finish_stats(stats):
    stats["today"] = stats["daily"].get(dt.date.today(), 0)
    stats["last_7d"] = sum(stats["daily"].values())
    return stats


def codex_session_days(path):
    previous = 0
    totals = {}
    with open(path, "rb") as handle:
        for line in handle:
            # Skip potentially very large tool results and images before decoding.
            if b'"token_count"' not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            current = extract_token_count(obj) if isinstance(obj, dict) else None
            if current is None or current < 0:
                continue
            delta = current - previous if current >= previous else current
            previous = current
            if delta:
                day = event_time(obj, path).date().isoformat()
                totals[day] = totals.get(day, 0) + delta
    return totals


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def jsonl_files(root):
    """Yield (path, stat key) for every .jsonl file below root.

    os.scandir avoids the pattern matching of a recursive glob, which matters
    with thousands of session files.
    """
    stack = [root]
    while stack:
        try:
            entries = os.scandir(stack.pop())
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.name.endswith(".jsonl"):
                        stat = entry.stat()
                        yield entry.path, (f"{stat.st_dev}:{stat.st_ino}:"
                                           f"{stat.st_size}:{stat.st_mtime_ns}")
                except OSError:
                    continue


def add_daily(stats, totals):
    """Add {iso day: count} totals to the window and all-time sums."""
    stats["all_time"] += sum(totals.values())
    window = stats["_iso"]
    for iso, count in totals.items():
        day = window.get(iso)
        if day is not None:
            stats["daily"][day] += count


def local_token_stats(days=7):
    stats = empty_stats(days)
    stats["_iso"] = {day.isoformat(): day for day in stats["daily"]}
    # Session logs can be many GB. Reuse daily totals only for unchanged files.
    cache_file = cache_location("daily-v1.json")
    cached = read_json(cache_file)
    updated = {}
    for path, key in jsonl_files(SESSIONS_DIR):
        totals = cached.get(key)
        if not isinstance(totals, dict) or not all(
            isinstance(n, int) and n >= 0 for n in totals.values()
        ):
            try:
                totals = codex_session_days(path)
            except OSError:
                continue
        updated[key] = totals
        add_daily(stats, totals)
    if updated.keys() != cached.keys():
        save_json(cache_file, updated)
    del stats["_iso"]
    return finish_stats(stats)


def claude_binary():
    binary = shutil.which("claude")
    if binary:
        return binary
    # VS Code ships its own CLI even if the user never installed one on PATH.
    pattern = "~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude"
    candidates = glob.glob(os.path.expanduser(pattern))
    return max((p for p in candidates if os.access(p, os.X_OK)),
               key=os.path.getmtime, default=None)


def fetch_claude_usage():
    binary = claude_binary()
    if not binary:
        return None
    # A control message only. No user turn, tools, project settings or saved session.
    command = [
        binary, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--no-session-persistence", "--strict-mcp-config", "--tools", "",
        "--settings", '{"disableAllHooks":true}', "--setting-sources", "user",
    ]
    request = {
        "type": "control_request", "request_id": "tokens",
        "request": {"subtype": "get_usage", "skip_behaviors": True},
    }
    result = subprocess.run(
        command, input=json.dumps(request) + "\n", capture_output=True, text=True,
        cwd=os.path.expanduser("~"), timeout=10, check=True,
    )
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if first_value(event, "type") != "control_response":
            continue
        reply = event.get("response")
        if (first_value(reply, "request_id") == "tokens"
                and reply.get("subtype") == "success"):
            return first_value(reply.get("response"), "rate_limits")
    return None


# (label, rate_limits key, entry kind in the newer `limits` list)
CLAUDE_WINDOWS = (("5h", "five_hour", "session"), ("7d", "seven_day", "weekly_all"))


def claude_window(limits, key, kind):
    """Return (used percent, seconds to reset) of one Claude window, or None."""
    window = first_value(limits, key)
    entries = first_value(limits, "limits")
    if not window and isinstance(entries, list):
        window = next((item for item in entries
                       if first_value(item, "kind") == kind), None)
    used = finite_number(first_value(window, "utilization", "percent"))
    precise = finite_number(first_value(window, "utilization_precise", "percent_precise"))
    if precise is not None and (used is None or used < 100):
        used = precise
    if used is None or used < 0:
        return None
    reset = first_value(window, "resets_at")
    if not reset:
        return used, None
    try:
        until = dt.datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError, OverflowError, OSError):
        return None
    remaining = until - time.time()
    # A window that has already reset says nothing about the current one.
    return (used, remaining) if remaining > 0 else None


def claude_windows(limits):
    """Every window the account reports: Pro and Max have 5h and 7d."""
    windows = []
    for label, key, kind in CLAUDE_WINDOWS:
        found = claude_window(limits, key, kind)
        if found:
            windows.append((label, *found))
    return windows


def claude_plan(config):
    account = config.get("oauthAccount")
    plan = plan_name(first_value(account, "organizationType"))
    tier = str(first_value(account, "userRateLimitTier") or "")
    if plan == "Max":
        for size in ("20x", "5x"):
            if size in tier:
                return f"Max {size}"
    return plan


def claude_quota():
    """Return (plan, [(label, used, reset)], source) for Claude Code."""
    config = read_json(CLAUDE_CONFIG)
    plan = claude_plan(config)
    try:
        limits = fetch_claude_usage()
    except (OSError, ValueError, subprocess.SubprocessError):
        limits = None
    if isinstance(limits, dict):
        windows = claude_windows(limits)
        return plan, windows, "Live" if windows else "Check /usage"

    # Only use a saved reading for the signed-in account and current window.
    account = first_value(config.get("oauthAccount"), "accountUuid")
    snapshot = config.get("cachedUsageUtilization")
    if not account:
        return plan, [], "Check login"
    if account != first_value(snapshot, "accountUuid"):
        return plan, [], "Check /usage"
    fetched = finite_number(snapshot.get("fetchedAtMs"))
    if not fetched or not 0 <= time.time() - fetched / 1000 < 7 * 86400:
        return plan, [], "Check /usage"
    windows = claude_windows(snapshot.get("utilization"))
    if not windows:
        return plan, [], "Check /usage"
    stamp = dt.datetime.fromtimestamp(fetched / 1000).strftime("%d.%m %H:%M")
    return plan, windows, f"Cache {stamp}"


def claude_transcript_messages(path):
    """Return {message id: [tokens, iso day]} for one Claude transcript."""
    messages = {}
    with open(path, "rb") as handle:
        for line in handle:
            if b'"usage"' not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict) or obj.get("type") != "assistant":
                continue
            message = obj.get("message")
            usage = first_value(message, "usage")
            key = first_value(message, "id") or obj.get("requestId") or obj.get("uuid")
            if not isinstance(usage, dict) or not isinstance(key, str):
                continue
            total = sum(max(0, as_int(usage.get(k)) or 0) for k in (
                "input_tokens", "output_tokens", "cache_read_input_tokens",
                "cache_creation_input_tokens",
            ))
            # One Claude response may be logged once per content block.
            if total > messages.get(key, (0, None))[0]:
                messages[key] = [total, event_time(obj, path).date().isoformat()]
    return messages


def claude_token_stats(days=7):
    stats = empty_stats(days)
    # Per-file message totals are reused for unchanged transcripts. Message
    # ids are kept so a response copied into another transcript counts once.
    cache_file = cache_location("claude-v1.json")
    cached = read_json(cache_file)
    updated = {}
    messages = {}
    for path, key in jsonl_files(os.path.join(CLAUDE_DIR, "projects")):
        found = cached.get(key)
        if not isinstance(found, dict):
            try:
                found = claude_transcript_messages(path)
            except OSError:
                continue
        updated[key] = found
        for message, entry in found.items():
            if (isinstance(entry, list) and len(entry) == 2
                    and entry[0] > messages.get(message, (0, None))[0]):
                messages[message] = entry
    if updated.keys() != cached.keys():
        save_json(cache_file, updated)
    stats["_iso"] = {day.isoformat(): day for day in stats["daily"]}
    totals = {}
    for total, iso in messages.values():
        totals[iso] = totals.get(iso, 0) + total
    add_daily(stats, totals)
    del stats["_iso"]
    return finish_stats(stats)


CHAT = (" ▄██████▄ ", "██ ▀ ▀ ▀██", " ▀█▀▀▀▀▀  ", " ▀        ")
CLOUD = ("    ▄██▄  ", " ▄███  ██▄", "██  ✳    █", " ▀▀▀▀▀▀▀▀ ")
MINT, PEACH = 79, 209


def compact(n):
    for scale, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
        if n >= scale * 0.9995:
            ratio = n / scale
            return (f"{ratio:.1f}" if ratio < 9.95 else f"{ratio:.0f}") + suffix
    return str(n)


def line_chart(daily, spacing, height=4):
    """Draw a connected line, using each Braille character as a 2 by 4 grid."""
    if not daily:
        return []
    width = spacing * len(daily)
    pixels = [[0] * width for _ in range(height)]
    bits = ((1, 2, 4, 64), (8, 16, 32, 128))
    peak = max(daily.values()) or 1
    bottom = 4 * height - 2
    previous = None
    for i, count in enumerate(daily.values()):
        x = i * 2 * spacing + spacing - 1
        y = bottom - round(count / peak * (bottom - 1))
        if previous:
            x0, y0 = previous
            steps = max(x - x0, abs(y - y0))
            for step in range(steps + 1):
                u = x0 + round(step * (x - x0) / steps)
                v = y0 + round(step * (y - y0) / steps)
                pixels[v // 4][u // 2] |= bits[u % 2][v % 4]
        for u in (x, x + 1):
            for v in (y - 1, y, y + 1):
                pixels[v // 4][u // 2] |= bits[u % 2][v % 4]
        previous = x, y

    lines = ["".join(chr(0x2800 + p) if p else " " for p in row) for row in pixels]
    lines.append("".join(day.strftime("%a")[:3].center(spacing) for day in daily))
    lines.append("".join(compact(n).center(spacing) for n in daily.values()))
    return lines


def panel(name, icon, quota, stats, spacing, shade, pad=False):
    def row(text, accent=True, bold=False):
        if pad:
            text = text.ljust(width)
        else:
            text = text.rstrip()
        if shade and accent and text.strip():
            emphasis = "1;" if bold else ""
            return f"\033[{emphasis}38;5;{shade}m{text}\033[0m"
        return text

    plan, windows, source = quota
    width = 7 * spacing
    header = [(name, True)]
    header += [(text, True) for text in window_lines(windows[:2], width - len(icon[0]) - 2)]
    if not windows:
        header.append(("Limits unavailable", True))
    elif not any(label == "5h" for label, _, _ in windows):
        header.append(("No 5h limit", False))
    while len(header) < 3:
        header.append(("", False))
    header.append((f"{plan} · {source}" if plan else source, False))
    lines = [row(f"{art}  {text}", bold=bold)
             for art, (text, bold) in zip(icon, header)]
    lines.extend([row(""), row("Local tokens used ".ljust(width, "─"))])
    for label, key in (("Today", "today"), ("Last 7d", "last_7d"), ("All time", "all_time")):
        text = label + fmt_int(stats[key]).rjust(width - len(label))
        lines.append(row(text, accent=key == "last_7d", bold=True))
    lines.extend([row(""), row("Last 7d · tokens / day ".ljust(width, "─"))])
    chart = line_chart(stats["daily"], spacing)
    lines.extend(row(text) for text in chart[:-2])
    lines.extend(row(text, accent=False) for text in chart[-2:])
    return lines


def window_lines(windows, room):
    """One line per window, in the most detailed format that fits."""
    formats = (
        "{label}  {left:.1f}% left · reset {reset}",
        "{label}  {left:.1f}% left · {reset}",
        "{label} {left:.0f}% left · {reset}",
        "{label} {left:.0f}% · {reset}",
        "{label} {left:.0f}%",
    )
    lines = []
    for form in formats:
        lines = []
        for label, used, reset in windows:
            left = max(0.0, min(100.0, 100 - used))
            text = form.format(label=label, left=left,
                               reset=short_duration(reset) if reset is not None else "")
            if reset is None:
                text = text.split(" · ")[0]
            lines.append(text)
        if all(len(line) <= room for line in lines):
            break
    return lines


def print_dashboard(codex, claude, width):
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb"
    spacing = 6 if width >= 88 else 5 if width >= 35 else 4
    alongside = width >= 74
    first = panel("ChatGPT / Codex", CHAT, *codex, spacing, color and MINT, pad=alongside)
    second = panel("Claude Code", CLOUD, *claude, spacing, color and PEACH)
    print()
    if alongside:
        for a, b in zip(first, second):
            print(a + "  │ " + b)
    else:
        print("\n".join(first + [""] + second))


def codex_quota():
    """Return ((plan, [(label, used, reset)], source), body) for Codex."""
    try:
        status, headers, body = fetch_codex_usage()
    except (OSError, RuntimeError, ValueError):
        status, headers, body = "failed", {}, None
    if status != 200:
        return (None, [], "Login / network"), None
    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (TypeError, ValueError):
        payload = None
    plan = plan_name(first_value(payload, "plan_type", "planType"))
    # Plans differ: Plus has 5h and 7d windows, Pro currently only 7d.
    windows = sorted(
        ((label, used, reset) for label, (used, reset)
         in parse_quota_payload(body, headers).items() if finite_number(used) is not None),
        key=lambda window: label_seconds(window[0]),
    )
    return (plan, windows, "Live" if windows else "No limit data"), body


def main():
    parser = argparse.ArgumentParser(
        prog="tokens",
        description="Codex and Claude Code usage limits with local token history.",
        epilog="Set NO_COLOR=1 to disable colors. Caches live in ~/.cache/codex-usage.",
    )
    parser.add_argument("--credits-total", type=positive_number, metavar="N",
                        help="reference credit total for the used percentage")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args()
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        codex = pool.submit(codex_quota)
        claude = pool.submit(claude_quota)
        codex_stats = local_token_stats()
        claude_stats = claude_token_stats()
    quota, body = codex.result()
    width = shutil.get_terminal_size().columns
    print_dashboard((quota, codex_stats), (claude.result(), claude_stats), width)
    if body is not None:
        print()
        print_credits(body, total=args.credits_total, width=width)
    print()


if __name__ == "__main__":
    main()
