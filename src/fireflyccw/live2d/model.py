from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

MUTED_MOTION_SOUNDS = {"表情组:点燃星海（点击）"}
VALID_MOODS = (
    "idle",
    "thinking",
    "cat",
    "sunglasses",
    "happy",
    "sad",
    "angry",
    "disdain",
    "cry",
    "sweat",
    "blank",
    "ignite",
    "smile",
    "watch",
    "cute",
)

_CHAT_MOOD_CUES: tuple[tuple[str, tuple[str, ...], re.Pattern[str] | None], ...] = (
    (
        "ignite",
        (
            "点燃星海", "燃尽", "星海", "全力以赴", "绝不放弃", "迎战",
            "萨姆", "失熵", "并肩作战", "决战", "燃起来", "冲锋", "🔥", "[[sticker:ignite]]",
            "[[sticker:sam_ignite]]", "[[sticker:sam_ready]]", "[[sticker:jk_cheer]]", "[[sticker:mg_wings]]",
        ),
        re.compile(r"\b(?:ignite|all out|never give up)\b"),
    ),
    (
        "cat",
        ("猫耳", "喵", "猫咪", "小猫", "猫猫", "蹭蹭", "🐱", "🐾", "(=^･ω･^=)", "[[sticker:cat]]"),
        re.compile(r"\b(?:cat ears?|meow|kitty|kitten|nyan|neko|rua)\b"),
    ),
    (
        "sunglasses",
        (
            "墨镜", "墨镜戴上", "戴墨镜", "帅呆", "酷毙", "低调耍帅",
            "耍帅", "好酷", "太酷", "真酷", "帅气", "装酷", "拉风", "😎", "[[sticker:sunglasses]]",
            "[[sticker:sam_thumbsup]]", "[[sticker:sam_salute]]",
        ),
        re.compile(r"\b(?:sunglasses|shades|badass|so cool|super cool)\b"),
    ),
    (
        "cry",
        (
            "流泪", "落泪", "哭出来", "痛哭", "眼泪", "哽咽",
            "大哭", "哭了", "呜呜", "泪目", "破防", "😭", "🥹", "QAQ", "(つд⊂)", "[[sticker:cry]]", "[[sticker:mg_tear]]",
        ),
        re.compile(r"\b(?:crying|tears|sobbing|weep|weeping)\b"),
    ),
    (
        "sad",
        (
            "难过", "伤心", "孤独", "孤单", "失落", "心疼", "遗憾", "抱歉",
            "寂寞", "对不起", "沮丧", "低落", "难受", "委屈", "可惜", "叹气", "😢", "😔", "😞", "(´・ω・｀)", "(｡•́︿•̀｡)",
        ),
        re.compile(r"\b(?:sad|lonely|sorry|apologize|heartbroken|depressed|regret)\b"),
    ),
    (
        "angry",
        (
            "生气", "气死", "可恶", "过分", "哼", "不许", "欺负",
            "讨厌", "烦死", "气人", "发火", "混蛋", "不讲理", "😠", "😤", "[[sticker:angry]]",
        ),
        re.compile(r"\b(?:angry|furious|annoying|unfair|mad at)\b"),
    ),
    (
        "disdain",
        (
            "无语", "鄙夷", "嫌弃", "切，", "算了吧", "敷衍",
            "白眼", "懒得理", "呵呵", "就这", "扯淡", "糊弄", "🙄", "(；一_一)",
        ),
        re.compile(r"\b(?:speechless|ridiculous|meh|whatever|pathetic)\b"),
    ),
    (
        "sweat",
        (
            "等、", "等一下", "尴尬", "不好意思", "汗", "咳咳", "哎呀", "手忙脚乱", "慌",
            "好累", "太累", "累了", "累死", "累坏", "心累", "有点累", "真累", "很累", "挺累", "累瘫",
            "疲惫", "熬夜", "崩溃", "报错", "卡住了", "卡壳", "头疼", "头痛", "加班", "赶工",
            "焦头烂额", "糟了", "糟糕", "完蛋", "救命", "出错", "出问题", "异常", "死循环",
            "翻车", "社死", "失误", "搞砸", "忘了", "忘带", "忘掉", "健忘", "差点忘", "给忘", "忘记了",
            "忙不过来", "撑不住", "😅", "🫠", "(>_<)", "(°ー°〃)", "[[sticker:sweat]]", "[[sticker:sam_overheat]]",
        ),
        re.compile(
            r"\b(?:bug|bugs|error|errors|exception|traceback|crash|crashed|stuck|"
            r"awkward|oops|uh oh|overtime|exhausted|tired|headache|panic|sweat|forgot)\b"
        ),
    ),
    (
        "blank",
        (
            "愣", "呆住", "居然", "竟然", "怎么会", "意外", "真的吗",
            "震惊", "傻眼", "懵", "不敢相信", "没想到", "什么情况", "啥情况", "惊呆", "目瞪口呆", "😮", "😳", "🤯", "😱", "[[sticker:shock]]",
        ),
        re.compile(r"\b(?:wait what|seriously|shocked|stunned|no way|unexpected)\b"),
    ),
    (
        "watch",
        (
            "一起看", "星空", "夜空", "看星星", "看海", "晚风",
            "看日落", "看晚霞", "看月亮", "赏月", "吹晚风", "眺望", "发呆",
            "看风景", "看烟花", "看电影", "追番", "看剧", "陪你看", "🌙", "🌌", "🌠", "🌟", "[[sticker:mg_hourglass]]",
        ),
        re.compile(r"\b(?:stargazing|sunset|night sky|watch together)\b"),
    ),
    (
        "cute",
        (
            "可爱", "火萤", "喜欢你", "乖", "贴贴", "摸摸头",
            "橡木蛋糕卷", "蛋糕卷", "甜点", "撒娇", "抱抱", "亲亲", "好甜", "心动",
            "好萌", "太萌", "萌萌", "卖萌", "比心", "夸夸", "🥰", "🍰", "💕", "🫶", "(*/ω＼*)", "(｡◕‿◕｡)",
            "[[sticker:cake]]", "[[sticker:love]]", "[[sticker:shy]]",
            "[[sticker:jk_letter]]", "[[sticker:jk_wink]]", "[[sticker:jk_shy]]", "[[sticker:jk_boba]]", "[[sticker:sam_cake]]",
            "[[sticker:mg_wish]]", "[[sticker:mg_shy]]",
        ),
        re.compile(r"\b(?:cute|adorable|sweetie|cuddle|hug|love you|headpat)\b"),
    ),
    (
        "happy",
        (
            "开心", "高兴", "太好了", "太棒了", "庆祝", "成功", "搞定", "哈哈", "嘻嘻", "嘿嘿",
            "恭喜", "厉害", "好耶", "万岁", "真棒", "干得漂亮", "真漂亮", "完美", "顺利",
            "赢了", "通关", "惊喜", "激动", "兴奋", "愉快", "快乐", "好棒", "超棒",
            "太赞", "完成了", "解决了", "修好了", "😄", "😆", "🥳", "🎉", "🙌", "ヽ(✿ﾟ▽ﾟ)ノ", "ヾ(≧▽≦*)o",
            "[[sticker:happy]]", "[[sticker:jk_sakura]]", "[[sticker:mg_smile]]",
        ),
        re.compile(
            r"\b(?:happy|yay|awesome|congrats|congratulations|celebrate|success|"
            r"succeeded|solved|nailed it|haha|hehe|hooray|great job|wonderful|fantastic|excited|glad)\b"
        ),
    ),
    (
        "thinking",
        (
            "想想", "想一想", "分析", "排查", "研究", "思路", "推理", "不确定", "考虑",
            "思考", "琢磨", "判断", "对比", "比较一下", "方案", "原理", "机制", "逻辑",
            "假设", "推测", "猜测", "估算", "权衡", "拆解", "梳理", "检查一下", "看一下",
            "查一下", "可能原因", "一方面", "另一方面", "步骤", "结论", "建议先", "为什么",
            "奇怪", "疑惑", "纳闷", "🤔", "[[sticker:thinking]]", "[[sticker:notebook]]",
            "[[sticker:jk_study]]", "[[sticker:sam_question]]", "[[sticker:mg_thinking]]",
        ),
        re.compile(
            r"\b(?:think|thinking|analyze|analysis|investigate|debug|reason|reasoning|"
            r"consider|uncertain|hypothesis|compare|approach|tradeoff|probably|curious|wonder)\b"
        ),
    ),
    (
        "smile",
        (
            "晚安", "早安", "陪你", "吹吹风", "歇一会儿", "慢慢来", "辛苦了", "放心",
            "早上好", "晚上好", "下午好", "中午好", "你好", "嗨，", "嗨！", "嗨~", "在呢", "我在呢",
            "一直都在", "好的", "好呀", "好哒", "没问题", "明白", "知道了", "收到", "加油",
            "谢谢", "感谢", "不客气", "别担心", "没事", "没关系", "休息", "喝口水",
            "保重", "照顾好自己", "祝你", "欢迎", "随时", "陪着你", "不用谢", "安啦",
            "挺好的", "不错", "😊", "🙂", "😌", "✨", "(´▽｀)", "[[sticker:tea]]", "[[sticker:wave]]", "[[sticker:sleepy]]",
            "[[sticker:jk_bye]]", "[[sticker:sam_protect]]", "[[sticker:mg_goodnight]]",
        ),
        re.compile(
            r"\b(?:good morning|good night|good afternoon|good evening|welcome|"
            r"thanks|thank you|no problem|sure thing|understood|got it|take care|"
            r"relax|rest well|cheer up)\b"
        ),
    ),
)


def _match_chat_mood(text: str) -> str | None:
    if not text:
        return None
    normalized = text.lower()
    for mood, keywords, pattern in _CHAT_MOOD_CUES:
        if any(keyword in normalized for keyword in keywords):
            return mood
        if pattern is not None and pattern.search(normalized):
            return mood
    return None


def infer_chat_mood(user_text: str, assistant_text: str, *, error: bool = False) -> str:
    if error:
        return "idle"
    return (
        _match_chat_mood(assistant_text)
        or _match_chat_mood(user_text)
        or "happy"
    )


@dataclass
class Live2DAsset:
    type: str
    path: str
    exists: bool


@dataclass
class Live2DManifest:
    model_path: Path
    model_url: str
    model_name: str
    assets: list[Live2DAsset]
    expression_names: list[str]
    motion_groups: dict[str, list[str]]
    motion_durations: dict[str, float]
    motion_sounds: dict[str, str]
    motion_sound_delays: dict[str, int]
    parse_error: str = ""
    moc_declared: bool = False
    textures_declared: bool = False

    @property
    def missing_assets(self) -> list[str]:
        return [asset.path for asset in self.assets if not asset.exists]

    @property
    def valid(self) -> bool:
        return (
            not self.parse_error and self.model_path.exists()
            and any(asset.type == "moc" and asset.exists for asset in self.assets)
            and any(asset.type == "texture" and asset.exists for asset in self.assets)
            and not self.missing_assets
        )


class Live2DModule:
    def __init__(self, asset_root: Path, configured_model: str | None = None):
        self.asset_root = asset_root.resolve()
        self.asset_root.mkdir(parents=True, exist_ok=True)
        self.configured_model = configured_model
        self._parse_error = ""

    def client_config(self) -> dict[str, object]:
        external_model_url = self._configured_external_model_url()
        if external_model_url:
            config = self._empty_config()
            config.update(
                {
                    "enabled": True,
                    "modelUrl": external_model_url,
                    "modelName": Path(urlparse(external_model_url).path).name or "configured-model",
                    "message": "Live2D model configured by URL",
                }
            )
            return config

        model_path = self._configured_model_path() or self._discover_model_path()
        if not model_path:
            return self._empty_config()

        manifest = self._build_manifest(model_path)
        return {
            "enabled": manifest.valid,
            "modelUrl": manifest.model_url,
            "assetRoot": "/assets/live2d/",
            "canvasId": "firefly-live2d",
            "runtimeCoreUrl": "/assets/live2d/Core/live2dcubismcore.min.js",
            "modelName": manifest.model_name,
            "modelDirectory": model_path.parent.relative_to(self.asset_root).as_posix(),
            "fileCount": len(manifest.assets),
            "missingAssets": manifest.missing_assets,
            "textureCount": sum(1 for asset in manifest.assets if asset.type == "texture"),
            "motionGroups": manifest.motion_groups,
            "motionDurations": manifest.motion_durations,
            "motionSounds": manifest.motion_sounds,
            "motionSoundDelays": manifest.motion_sound_delays,
            "expressionNames": manifest.expression_names,
            "source": {
                "repository": "Scighost/Firefly",
                "url": "https://github.com/Scighost/Firefly",
                "commit": "2d92ce5b2394cd993828b91afad6545156f14927",
            },
            "message": (
                "Live2D model ready" if manifest.valid
                else ("Live2D model JSON could not be read or parsed" if manifest.parse_error
                      else "Live2D model is missing required Moc or Textures"
                      if not manifest.moc_declared or not manifest.textures_declared
                      else "Live2D model has missing assets")
            ),
        }

    def _empty_config(self) -> dict[str, object]:
        return {
            "enabled": False,
            "modelUrl": None,
            "assetRoot": "/assets/live2d/",
            "canvasId": "firefly-live2d",
            "runtimeCoreUrl": "/assets/live2d/Core/live2dcubismcore.min.js",
            "modelName": None,
            "modelDirectory": None,
            "fileCount": 0,
            "missingAssets": [],
            "textureCount": 0,
            "motionGroups": {},
            "motionDurations": {},
            "motionSounds": {},
            "motionSoundDelays": {},
            "expressionNames": [],
            "source": None,
            "message": "Live2D assets are not installed yet",
        }

    def _configured_model_path(self) -> Path | None:
        if not self.configured_model:
            return None
        parsed = urlparse(self.configured_model)
        if parsed.scheme in {"http", "https"} or self.configured_model.startswith("/"):
            return None

        candidate = Path(self.configured_model).expanduser()
        if not candidate.is_absolute():
            candidate = self.asset_root / candidate
        candidate = candidate.resolve()
        if candidate.exists() and candidate.is_file() and candidate.is_relative_to(self.asset_root):
            return candidate
        return None

    def _configured_external_model_url(self) -> str | None:
        if not self.configured_model:
            return None
        parsed = urlparse(self.configured_model)
        if parsed.scheme in {"http", "https"} or self.configured_model.startswith("/"):
            return self.configured_model
        return None

    def _discover_model_path(self) -> Path | None:
        patterns = ("*.model3.json", "*.model.json", "model3.json", "model.json")
        candidates: list[Path] = []
        for pattern in patterns:
            candidates.extend(path for path in self.asset_root.rglob(pattern) if path.is_file())
        if not candidates:
            return None
        candidates.sort(key=self._model_sort_key)
        return candidates[0].resolve()

    def _model_sort_key(self, path: Path) -> tuple[int, int, str]:
        relative = path.resolve().relative_to(self.asset_root).as_posix()
        firefly_rank = 0 if relative.startswith("firefly/") else 1
        return (firefly_rank, len(path.parts), relative)

    def _build_manifest(self, model_path: Path) -> Live2DManifest:
        model_path = model_path.resolve()
        data = self._load_model_json(model_path)
        parse_error = self._parse_error
        references = data.get("FileReferences", {}) if isinstance(data, dict) else {}
        if not isinstance(references, dict):
            references = {}

        assets = self._collect_referenced_assets(model_path.parent, references)
        return Live2DManifest(
            model_path=model_path,
            model_url=self._asset_url(model_path),
            model_name=model_path.stem.removesuffix(".model3"),
            assets=assets,
            expression_names=self._expression_names(references),
            motion_groups=self._motion_groups(model_path.parent, references),
            motion_durations=self._motion_durations(model_path.parent, references),
            motion_sounds=self._motion_sounds(references),
            motion_sound_delays=self._motion_sound_delays(references),
            parse_error=parse_error,
            moc_declared=isinstance(references.get("Moc"), str) and bool(references["Moc"].strip()),
            textures_declared=any(
                isinstance(texture, str) and bool(texture.strip())
                for texture in self._as_list(references.get("Textures"))
            ),
        )

    def _load_model_json(self, model_path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(model_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as error:
            self._parse_error = str(error)
            return None
        if not isinstance(data, dict):
            self._parse_error = "model JSON must be an object"
            return None
        self._parse_error = ""
        return data

    def _collect_referenced_assets(self, model_dir: Path, references: dict[str, Any]) -> list[Live2DAsset]:
        assets: list[Live2DAsset] = []

        self._add_asset(assets, model_dir, "moc", references.get("Moc"))
        self._add_asset(assets, model_dir, "physics", references.get("Physics"))
        physics_v2 = references.get("PhysicsV2")
        if isinstance(physics_v2, dict):
            self._add_asset(assets, model_dir, "physics", physics_v2.get("File"))

        for texture in self._as_list(references.get("Textures")):
            self._add_asset(assets, model_dir, "texture", texture)

        for expression in self._as_list(references.get("Expressions")):
            if isinstance(expression, dict):
                self._add_asset(assets, model_dir, "expression", expression.get("File"))

        motions = references.get("Motions")
        if isinstance(motions, dict):
            for entries in motions.values():
                for motion in self._as_list(entries):
                    if not isinstance(motion, dict):
                        continue
                    self._add_asset(assets, model_dir, "motion", motion.get("File"))
                    self._add_asset(assets, model_dir, "sound", motion.get("Sound"))

        return self._dedupe_assets(assets)

    def _add_asset(self, assets: list[Live2DAsset], model_dir: Path, asset_type: str, value: Any) -> None:
        if not isinstance(value, str) or not value.strip():
            return
        relative = value.strip()
        candidate = (model_dir / relative).resolve()
        exists = candidate.exists() and candidate.is_file() and candidate.is_relative_to(self.asset_root)
        assets.append(Live2DAsset(asset_type, relative, exists))

    @staticmethod
    def _dedupe_assets(assets: list[Live2DAsset]) -> list[Live2DAsset]:
        deduped: dict[tuple[str, str], Live2DAsset] = {}
        for asset in assets:
            deduped[(asset.type, asset.path)] = asset
        return list(deduped.values())

    def _expression_names(self, references: dict[str, Any]) -> list[str]:
        names: list[str] = []
        for expression in self._as_list(references.get("Expressions")):
            if isinstance(expression, dict) and expression.get("Name"):
                names.append(str(expression["Name"]))
        return names

    def _motion_groups(self, model_dir: Path, references: dict[str, Any]) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        motions = references.get("Motions")
        if not isinstance(motions, dict):
            return groups
        for group, entries in motions.items():
            groups[str(group)] = [
                str(motion.get("Name") or motion.get("File") or "motion")
                if self._motion_file_exists(model_dir, motion) or motion.get("Expression") else ""
                for motion in self._as_list(entries)
                if isinstance(motion, dict)
            ]
        return groups

    def _motion_file_exists(self, model_dir: Path, motion: dict[str, Any]) -> bool:
        file = motion.get("File")
        if not isinstance(file, str) or not file.strip():
            return False
        path = (model_dir / file.strip()).resolve()
        return path.exists() and path.is_file() and path.is_relative_to(self.asset_root)

    def _motion_durations(self, model_dir: Path, references: dict[str, Any]) -> dict[str, float]:
        durations: dict[str, float] = {}
        motions = references.get("Motions")
        if not isinstance(motions, dict):
            return durations
        for group, entries in motions.items():
            for motion in self._as_list(entries):
                if not isinstance(motion, dict):
                    continue
                name = str(motion.get("Name") or motion.get("File") or "motion")
                duration = self._motion_duration(model_dir, motion)
                if duration > 0:
                    durations[f"{group}:{name}"] = duration
        return durations

    def _motion_duration(self, model_dir: Path, motion: dict[str, Any]) -> float:
        file = motion.get("File")
        if isinstance(file, str) and file.strip():
            path = (model_dir / file.strip()).resolve()
            if path.exists() and path.is_file() and path.is_relative_to(self.asset_root):
                try:
                    data = json.loads(path.read_text(encoding="utf-8-sig"))
                    duration = data.get("Meta", {}).get("Duration") if isinstance(data, dict) else None
                    return float(duration or 0)
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    return 0.0
        try:
            return float(motion.get("MotionDuration") or 0)
        except (TypeError, ValueError):
            return 0.0

    def _motion_sounds(self, references: dict[str, Any]) -> dict[str, str]:
        sounds: dict[str, str] = {}
        motions = references.get("Motions")
        if not isinstance(motions, dict):
            return sounds
        for group, entries in motions.items():
            for motion in self._as_list(entries):
                if not isinstance(motion, dict) or not isinstance(motion.get("Sound"), str):
                    continue
                name = str(motion.get("Name") or motion.get("File") or "motion")
                key = f"{group}:{name}"
                if key not in MUTED_MOTION_SOUNDS:
                    sounds[key] = motion["Sound"].strip()
        return sounds

    def _motion_sound_delays(self, references: dict[str, Any]) -> dict[str, int]:
        delays: dict[str, int] = {}
        motions = references.get("Motions")
        if not isinstance(motions, dict):
            return delays
        for group, entries in motions.items():
            for motion in self._as_list(entries):
                if not isinstance(motion, dict) or not motion.get("Sound"):
                    continue
                name = str(motion.get("Name") or motion.get("File") or "motion")
                key = f"{group}:{name}"
                if key in MUTED_MOTION_SOUNDS:
                    continue
                try:
                    delays[key] = int(motion.get("SoundDelay") or 0)
                except (TypeError, ValueError):
                    delays[key] = 0
        return delays

    @staticmethod
    def _as_list(value: Any) -> list[Any]:
        return value if isinstance(value, list) else []

    def _asset_url(self, path: Path) -> str:
        relative = path.resolve().relative_to(self.asset_root).as_posix()
        return f"/assets/live2d/{relative}"
