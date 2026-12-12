"""Privacy-gated memory helpers for the desktop companion."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from pathlib import Path

from fireflyccw.thinking import split_thinking

from .chat_network import ChatMemoryNetwork
from .core import fingerprint, transaction
from .extraction_events import (
    auto_memory_setting, chat_input_hash, claim_extraction, complete_extraction_in_transaction,
    ensure_extraction_events, fail_extraction,
)
from .extractors import _records, parse_json_object
from .middleware import message_text

logger = logging.getLogger(__name__)

COMPANION_MEMORY_MODES = ("off", "replies_only", "replies_and_habits")
DEFAULT_COMPANION_MEMORY_MODE = "replies_and_habits"
COMPANION_CONVERSATION_ID = "desktop-companion"
COMPANION_REPLY_VERSION = "companion-reply-v1"
COMPANION_OBSERVATION_VERSION = "companion-observation-v1"

_DEFAULT_PRIVACY_KEYWORDS = (
    "password", "1password", "bitwarden", "keepass", "lastpass", "keychain", "vault",
    "incognito", "inprivate", "private browsing", "无痕", "隐私窗口",
    "密码", "密钥", "支付", "支付宝", "微信支付", "银行", "网银", "收银台", "checkout",
    "wallet", "authenticator", "otp", "totp",
)

MEMORY_SENSITIVE_PROCESSES = frozenset({
    name
    for name in (
        "wechat.exe", "weixin.exe", "qq.exe", "tim.exe", "feishu.exe", "lark.exe",
        "dingtalk.exe", "telegram.exe", "whatsapp.exe", "discord.exe", "slack.exe",
        "outlook.exe", "thunderbird.exe", "foxmail.exe", "winword.exe", "excel.exe",
        "powerpnt.exe", "wps.exe", "et.exe", "wpp.exe", "acrord32.exe", "acrobat.exe",
        "1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "mstsc.exe",
        "anydesk.exe", "teamviewer.exe", "todesk.exe", "sunloginclient.exe",
        "powershell.exe", "pwsh.exe", "cmd.exe", "windowsterminal.exe",
    )
} | {
    name.removesuffix(".exe")
    for name in (
        "wechat.exe", "weixin.exe", "qq.exe", "tim.exe", "feishu.exe", "lark.exe",
        "dingtalk.exe", "telegram.exe", "whatsapp.exe", "discord.exe", "slack.exe",
        "outlook.exe", "thunderbird.exe", "foxmail.exe", "winword.exe", "excel.exe",
        "powerpnt.exe", "wps.exe", "et.exe", "wpp.exe", "acrord32.exe", "acrobat.exe",
        "1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "mstsc.exe",
        "anydesk.exe", "teamviewer.exe", "todesk.exe", "sunloginclient.exe",
        "powershell.exe", "pwsh.exe", "cmd.exe", "windowsterminal.exe",
    )
})

MEMORY_SENSITIVE_KEYWORDS = tuple(dict.fromkeys(_DEFAULT_PRIVACY_KEYWORDS + (
    "微信", "企业微信", "钉钉", "飞书", "邮箱", "收件箱", "发件箱", "私信", "聊天记录",
    "请假", "简历", "合同", "工资", "薪酬", "社保", "医保", "医院", "病历", "体检",
    "门诊", "处方", "身份证", "护照", "驾驶证", "银行卡", "信用卡", "账单", "发票",
    "转账", "余额", "验证码", "登录", "注册", "证券", "券商", "税务", "政务", "保密",
    "机密", "内部资料", "令牌", "私钥", "口令", ".env", "secret", "token", "api_key", "apikey",
    "api key", "api-key", "private key", "passwd",
    "id_rsa", "mail.google", "outlook.live", "mail.qq", "mail.163", "webmail", "banking",
    "alipay", "wechatpay",
)))

COMPANION_REPLY_PROMPT = """只输出 JSON，格式为 {"nodes": [...], "edges": [...]}。
从这次桌面陪伴对话中提取稳定、低敏感度的用户习惯、偏好、兴趣、近期心情或计划。
只记录用户本人明确表达或合理概括的长期信息；禁止提取秘密、密码、令牌、个人证件、
联系方式、文件名或路径、第三方聊天内容、办公文档内容、屏幕上的一次性细节。
不要生成 supersedes。没有可靠增量就返回空列表。node_type 必须是
core_profile/relationship/entity/event/commitment/state，epistemic_type 必须是
explicit/inferred；edges 使用 source_label、target_label、relation。"""

_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----", re.I)
_SECRET_TOKEN_RES = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}", re.I | re.ASCII),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}", re.ASCII),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}", re.ASCII),
    re.compile(r"\bAIza[A-Za-z0-9_-]{10,}", re.ASCII),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}", re.ASCII),
    re.compile(r"\bBearer\s+\S+", re.I | re.ASCII),
)
_CREDENTIAL_RE = re.compile(
    r"(?:password|passwd|secret|token|api_key|apikey|验证码|密码)\s*[:=：]\s*\S+",
    re.I,
)
_CHINESE_ID_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])"
    r"(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_BANK_CARD_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){15,18}(?!\d)")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
# Reject paths and filenames before truncating a topic, quote or model-generated field.
# A Chinese character following an extension is not a regex word boundary.
_PATH_OR_URL_RE = re.compile(r"\\|/\S|www\.", re.I)
_FILE_RE = re.compile(r"\.(?:[a-z][a-z0-9_-]*|7z|3gp|3ds)|\b(?:Dockerfile|Makefile)\b", re.I | re.ASCII)


def _process_basename(process_name: str) -> str:
    return re.split(r"[\\/]", str(process_name or "").strip())[-1].casefold()


def _privacy_helpers():
    # Imported lazily because screen_companion imports this module from its worker path.
    try:
        from fireflyccw.screen_companion import (
            is_sensitive_window,
            parse_ignore_keywords,
        )
    except Exception:
        def parse_ignore_keywords(raw: str) -> tuple[str, ...]:
            if not isinstance(raw, str) or not raw.strip():
                return ()
            return tuple(item.strip().casefold() for item in re.split(r"[,，\n]+", raw) if item.strip())

        def is_sensitive_window(title: str, process_name: str = "", extra_keywords: str = "") -> bool:
            haystack = f"{title or ''} {process_name or ''}".casefold()
            return any(keyword and keyword.casefold() in haystack
                       for keyword in (*_DEFAULT_PRIVACY_KEYWORDS, *parse_ignore_keywords(extra_keywords)))

    return is_sensitive_window, parse_ignore_keywords


def is_memory_sensitive_context(
    title: str = "", process_name: str = "", extra_keywords: str = "", topic: str = "",
) -> bool:
    process = _process_basename(process_name)
    if process in MEMORY_SENSITIVE_PROCESSES:
        return True
    is_sensitive_window, parse_ignore_keywords = _privacy_helpers()
    if is_sensitive_window(title, process_name, extra_keywords):
        return True
    haystack = f"{title or ''} {process_name or ''} {topic or ''}".casefold()
    keywords = (*MEMORY_SENSITIVE_KEYWORDS, *parse_ignore_keywords(extra_keywords))
    return any(keyword and keyword.casefold() in haystack for keyword in keywords)


def contains_sensitive_text(text: str) -> bool:
    if not isinstance(text, str) or not text:
        return False
    text = unicodedata.normalize("NFKC", text)
    if _PRIVATE_KEY_RE.search(text) or _CREDENTIAL_RE.search(text):
        return True
    if any(pattern.search(text) for pattern in _SECRET_TOKEN_RES):
        return True
    if any(pattern.search(text) for pattern in (
        _CHINESE_ID_RE, _MOBILE_RE, _BANK_CARD_RE, _EMAIL_RE, _PATH_OR_URL_RE, _FILE_RE,
    )):
        return True
    lowered = text.casefold()
    return any(keyword.casefold() in lowered for keyword in MEMORY_SENSITIVE_KEYWORDS)


def sanitize_topic_for_memory(topic: str, extra_keywords: str = "") -> str:
    if not isinstance(topic, str):
        return ""
    if not topic.strip() or contains_sensitive_text(topic):
        return ""
    if is_memory_sensitive_context(topic=topic, extra_keywords=extra_keywords):
        return ""
    value = " ".join(topic.split())[:32].strip()
    if not value or contains_sensitive_text(value):
        return ""
    if is_memory_sensitive_context(topic=value, extra_keywords=extra_keywords):
        return ""
    return value


def _skip(reason: str, *, habits: bool = False) -> dict:
    result = {"skipped": True, "reason": reason, "nodes": 0}
    if not habits:
        result["edges"] = 0
    return result


def _model_json(model, payload: dict) -> dict:
    raw = model.invoke(COMPANION_REPLY_PROMPT + "\n" + json.dumps(payload, ensure_ascii=False))
    if isinstance(raw, str):
        text = raw
    else:
        try:
            text = message_text(raw)
        except Exception:
            text = str(raw)
    _, visible = split_thinking(text)
    data = parse_json_object(visible)
    if data is None:
        raise ValueError("Invalid companion memory response")
    return data


def _node_is_formal(network: ChatMemoryNetwork, node: dict) -> bool:
    if node["pinned"] or node.get("confirmed_at") or node.get("memory_origin") in ("manual", "user_confirmed"):
        return True
    if node.get("extraction_source") in ("companion_reply", "companion_observation"):
        return False
    rows = network.db.execute(
        "SELECT conversation_id FROM memory_sources WHERE target_kind='node' AND target_id=?",
        (node["id"],),
    ).fetchall()
    return not rows or any(row["conversation_id"] != COMPANION_CONVERSATION_ID for row in rows)


def _existing_node(network: ChatMemoryNetwork, node_type: str, label: str) -> dict | None:
    row = network.db.execute(
        "SELECT * FROM memory_nodes WHERE node_type=? AND label=? COLLATE NOCASE "
        "AND status IN ('active','dormant') ORDER BY id DESC LIMIT 1",
        (node_type, label),
    ).fetchone()
    if row is None:
        return None
    from .core import decode_row
    return decode_row(row)


def _is_suppressed(network: ChatMemoryNetwork, label: str) -> bool:
    return network.db.execute(
        "SELECT 1 FROM memory_suppressions WHERE label=? COLLATE NOCASE LIMIT 1",
        (label,),
    ).fetchone() is not None


def _private_text(text: str, extra_keywords: str) -> bool:
    return contains_sensitive_text(text) or is_memory_sensitive_context(
        topic=text, extra_keywords=extra_keywords,
    )


def _apply_companion_reply(network: ChatMemoryNetwork, data: dict, provenance: dict, extra_keywords: str) -> dict:
    """Only validated fields enter the caller's graph transaction."""
    counts = {"skipped": False, "nodes": 0, "edges": 0}
    labels: dict[str, int] = {}
    for item in _records(data, "nodes"):
        node_type = item.get("node_type")
        if node_type not in ("core_profile", "relationship", "entity", "event", "commitment", "state"):
            continue
        label, summary = item.get("label"), item.get("summary", "")
        aliases = item.get("aliases", [])
        if (not isinstance(label, str) or not label.strip() or len(label) > 120
                or not isinstance(summary, str) or len(summary) > 2000
                or not isinstance(aliases, list) or len(aliases) > 20
                or any(not isinstance(alias, str) or len(alias) > 120 for alias in aliases)
                or item.get("sensitivity", "normal") != "normal"
                or _private_text(" ".join([label, summary, *aliases]), extra_keywords)):
            continue
        label = label.strip()
        key = label.casefold()
        if key in labels or _is_suppressed(network, label):
            continue
        old = _existing_node(network, node_type, label)
        if old is not None:
            if old["review_state"] == "rejected" or old["sensitivity"] != "normal":
                continue
            if old["review_state"] == "accepted" or _node_is_formal(network, old):
                labels[key] = old["id"]
                continue
        explicit = item.get("epistemic_type") == "explicit"
        node = network._upsert_node(
            node_type, label, summary.strip(), aliases=aliases,
            epistemic_type="explicit" if explicit else "inferred",
            strength=None if old else (0.42 if explicit else 0.35),
            source="auto", review_state="candidate", **provenance,
        )
        if node is not None:
            counts["nodes"] += 1
            if node["status"] in ("active", "dormant"):
                labels[key] = node["id"]

    seen = set()
    for item in _records(data, "edges"):
        fields = [item.get(key) for key in ("source_label", "target_label", "relation")]
        if (not all(isinstance(value, str) and value.strip() for value in fields)
                or item.get("sensitivity", "normal") != "normal"
                or _private_text(" ".join(fields), extra_keywords)):
            continue
        src, dst, relation = (value.strip() for value in fields)
        source, target = labels.get(src.casefold()), labels.get(dst.casefold())
        key = (source, target, relation)
        if source is None or target is None or source == target or key in seen:
            continue
        seen.add(key)
        network.upsert_edge(source, target, relation, **provenance)
        counts["edges"] += 1
    return counts


def record_companion_reply_memory(
    data_root: Path,
    user_text: str,
    assistant_text: str,
    *,
    topic: str = "",
    window_title: str = "",
    process_name: str = "",
    extra_keywords: str = "",
    memory_mode: str = DEFAULT_COMPANION_MEMORY_MODE,
    model=None,
    message_id: int | str | None = None,
) -> dict:
    if memory_mode not in {"replies_only", "replies_and_habits"} or not str(user_text or "").strip():
        return _skip("disabled_or_empty")
    if is_memory_sensitive_context(window_title, process_name, extra_keywords, topic):
        return _skip("sensitive_context")
    if _private_text(user_text, extra_keywords) or _private_text(assistant_text, extra_keywords):
        return _skip("sensitive_text")
    if model is None:
        return {"skipped": False, "nodes": 0, "edges": 0}

    safe_topic = sanitize_topic_for_memory(topic, extra_keywords)
    payload = {
        "topic": safe_topic,
        "user": str(user_text).strip()[:500],
        "assistant": str(assistant_text).strip()[:500],
    }
    # Never collapse identical replies across distinct turns without a stable ID.
    turn = str(message_id).strip() if message_id is not None else ""
    if turn and (not re.fullmatch(r"[a-zA-Z0-9_:-]{1,128}", turn) or _private_text(turn, extra_keywords)):
        turn = "hash:" + fingerprint(turn)
    provenance = {
        "conversation_id": COMPANION_CONVERSATION_ID, "message_id": turn or None,
        "quote_excerpt": f"[桌面陪伴]{f'({safe_topic}) ' if safe_topic else ''}{payload['user'][:160]}",
        "extraction_source": "companion_reply", "extractor_version": COMPANION_REPLY_VERSION,
    }
    try:
        with closing(ChatMemoryNetwork(data_root)) as network:
            setting = auto_memory_setting(network.db)
            if not setting[0]:
                return _skip("disabled")
            claim = None
            if turn:
                ensure_extraction_events(network.db)
                claim = claim_extraction(
                    network.db, COMPANION_CONVERSATION_ID, turn, chat_input_hash(user_text, assistant_text),
                    extractor_version=COMPANION_REPLY_VERSION,
                )
                if not claim.claimed:
                    return _skip(claim.status)
            try:
                data = _model_json(model, payload)
                with transaction(network.db):
                    if auto_memory_setting(network.db) != setting:
                        result = _skip("disabled")
                    else:
                        result = _apply_companion_reply(network, data, provenance, extra_keywords)
                    if claim:
                        complete_extraction_in_transaction(network.db, claim.event_id, claim.claim_token, result)
                return result
            except Exception as error:
                if claim:
                    # Provider exceptions can contain request bodies, paths or credentials.
                    fail_extraction(network.db, claim.event_id, claim.claim_token, type(error).__name__)
                raise
    except Exception as error:
        logger.warning("Companion memory extraction failed: %s", type(error).__name__)
        return {"ok": False, "error": type(error).__name__, "nodes": 0, "edges": 0}


def classify_safe_habit(process_name: str, topic: str) -> tuple[str, str, str, str] | None:
    process = _process_basename(process_name)
    value = str(topic or "").casefold()
    if process in {
        "code.exe", "cursor.exe", "pycharm64.exe", "idea64.exe", "devenv.exe",
        "webstorm64.exe", "windsurf.exe", "goland64.exe", "clion64.exe",
    } or any(item in value for item in ("代码", "编程", "github", "调试", "开发", "python", "typescript", "rust")):
        return ("coding", "core_profile", "常做代码开发", "桌面陪伴多次观察到用户在写代码或看开发资料（推测）")
    if any(item in value for item in ("直播", "电竞", "赛事", "虎牙", "斗鱼", "弹幕", "选手数据", "twitch")):
        return ("esports_stream", "entity", "常看电竞直播", "桌面陪伴多次观察到用户在看游戏或赛事直播（推测）")
    if process in {"starrail.exe", "yuanshen.exe", "genshinimpact.exe", "steam.exe", "valorant.exe", "league of legends.exe"} or any(
        item in value for item in ("星穹铁道", "原神", "绝区零", "游戏", "steam", "攻略")
    ):
        return ("gaming", "core_profile", "平时喜欢玩游戏", "桌面陪伴多次观察到用户在玩或关注游戏内容（推测）")
    if any(item in value for item in ("b站", "bilibili", "番剧", "动画", "电影", "视频", "youtube")):
        return ("video_watching", "core_profile", "常刷视频与番剧", "桌面陪伴多次观察到用户在看视频或番剧（推测）")
    if any(item in value for item in ("论文", "arxiv", "文献", "学术", "scholar", "zotero")):
        return ("academic_reading", "core_profile", "常看学术文献", "桌面陪伴多次观察到用户在浏览公开学术文献（推测）")
    if process in {"cloudmusic.exe", "qqmusic.exe", "spotify.exe", "foobar2000.exe", "applemusic.exe"} or any(
        item in value for item in ("音乐", "歌单", "听歌")
    ):
        return ("music", "core_profile", "平时常听音乐", "桌面陪伴多次观察到用户在听音乐（推测）")
    return None


def _observation_setting(data_root: Path) -> tuple[bool, int]:
    # A disabled chat graph must not accumulate samples for later promotion. Avoid
    # creating or migrating a chat database just to check the switch.
    path = Path(data_root) / "memory" / "chat_network.sqlite"
    if not path.is_file():
        return True, 0
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("PRAGMA table_info(chat_memory_options)").fetchone():
            return True, 0
        return auto_memory_setting(db)


def record_companion_habit_observation(
    data_root: Path,
    *,
    topic: str = "",
    window_title: str = "",
    process_name: str = "",
    extra_keywords: str = "",
    memory_mode: str = DEFAULT_COMPANION_MEMORY_MODE,
    now: float | None = None,
    min_count: int = 3,
    cooldown_seconds: float = 600.0,
) -> dict:
    if memory_mode != "replies_and_habits":
        return _skip("habits_disabled", habits=True)
    if (
        is_memory_sensitive_context(window_title, process_name, extra_keywords, topic)
        or contains_sensitive_text(topic)
    ):
        return _skip("sensitive_context", habits=True)
    safe_topic = sanitize_topic_for_memory(topic, extra_keywords)
    habit = classify_safe_habit(process_name, safe_topic)
    if habit is None:
        return _skip("unclassified", habits=True)

    from .companion_store import CompanionObservationStore

    now = time.time() if now is None else float(now)
    habit_key, node_type, label, summary = habit
    try:
        setting = _observation_setting(data_root)
        if not setting[0]:
            return _skip("disabled", habits=True)
        with CompanionObservationStore(data_root) as store:
            observation = store.record_observation(
                habit_key,
                node_type=node_type,
                label=label,
                summary=summary,
                observed_at=now,
                cooldown_seconds=cooldown_seconds,
                min_count=min_count,
                context_class="screen_safe",
            )
            if observation.get("skipped"):
                return {"skipped": True, "reason": observation["reason"], "count": observation["count"], "nodes": 0}
            result = {
                "skipped": False,
                "nodes": 0,
                "count": observation["count"],
                "first_seen": observation["first_seen"],
                "last_seen": observation["last_seen"],
                "promotion_threshold": observation["promotion_threshold"],
            }
            if not observation["should_promote"]:
                return result
            with closing(ChatMemoryNetwork(data_root)) as network, transaction(network.db):
                if auto_memory_setting(network.db) != setting:
                    return {**result, "skipped": True, "reason": "disabled"}
                old = _existing_node(network, node_type, label)
                if _is_suppressed(network, label) or (old and old["review_state"] == "rejected"):
                    store.mark_suppressed(habit_key, now=now)
                    return {**result, "reason": "suppressed"}
                if old is None or (
                    old["sensitivity"] == "normal" and old["review_state"] == "accepted"
                    and old["epistemic_type"] == "inferred" and old["summary"] == summary
                    and not _node_is_formal(network, old)
                ):
                    node = network._upsert_node(
                        node_type, label, summary, epistemic_type="inferred",
                        strength=None if old is not None else 0.35,
                        source="auto", review_state="accepted",
                        conversation_id=COMPANION_CONVERSATION_ID,
                        extraction_source="companion_observation", extractor_version=COMPANION_OBSERVATION_VERSION,
                        quote_excerpt=f"[桌面习惯聚合] 观察到 {observation['count']} 次非敏感同类活动",
                    )
                    result["nodes"] = int(node is not None)
            store.mark_written(habit_key, observation["count"])
            return result
    except Exception as error:
        logger.exception("Companion habit write failed")
        return {"ok": False, "error": str(error), "nodes": 0}
