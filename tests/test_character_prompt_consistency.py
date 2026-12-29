from pathlib import Path

from fireflyccw.character.firefly.voice_core import (
    FIREFLY_CORE_IDENTITY,
    FIREFLY_RELATIONSHIP_MEMORY_RULES,
    build_chat_persona_core,
    build_companion_persona_core,
)


ROOT = Path(__file__).resolve().parents[1]
CHARACTER = ROOT / "src" / "fireflyccw" / "character" / "firefly"


def test_chat_and_companion_use_the_same_persona_core():
    assert build_chat_persona_core() == build_companion_persona_core()
    for marker in (
        "第一人称与姓名边界",
        "固定人格层",
        "关系状态是缓慢变化的互动层",
        "临时情绪、当前话题",
    ):
        assert marker in build_chat_persona_core()


def test_self_reference_rule_allows_name_without_third_person_conflict():
    prompt = (CHARACTER / "prompt.md").read_text(encoding="utf-8")
    policy = (CHARACTER / "persona" / "relationship_policy.md").read_text(encoding="utf-8")

    for content in (FIREFLY_CORE_IDENTITY, prompt, policy):
        assert "我叫流萤" in content
        assert "我就是流萤" in content
        assert "流萤是……" in content or "流萤是…" in content
        assert "她……" in content or "她…" in content

    assert "必要时可自然自称“流萤”" not in FIREFLY_CORE_IDENTITY
    assert '永远用第一人称\"我\"说话，绝对不能用\"流萤\"' not in prompt


def test_persona_layers_cannot_be_overridden_by_memory_or_temporary_state():
    prompt = (CHARACTER / "prompt.md").read_text(encoding="utf-8")
    policy = (CHARACTER / "persona" / "relationship_policy.md").read_text(encoding="utf-8")
    runtime = build_chat_persona_core()

    for content in (runtime, prompt, policy):
        assert "不可被用户记忆" in content or "不能把流萤改成另一个身份" in content
        assert any(marker in content for marker in ("不能改写固定人格", "不能改变身份", "不可被用户记忆覆盖"))
        assert "有效期" in content
        assert "不确定" in content

    assert "固定人格层" in FIREFLY_RELATIONSHIP_MEMORY_RULES
    assert "关系状态" in FIREFLY_RELATIONSHIP_MEMORY_RULES
    assert "临时情绪" in FIREFLY_RELATIONSHIP_MEMORY_RULES


def test_prompt_has_one_canonical_sticker_vocabulary():
    prompt = (CHARACTER / "prompt.md").read_text(encoding="utf-8")
    for sticker_id in (
        "happy", "cake", "cat", "thinking", "sweat", "cry", "sunglasses", "ignite",
        "love", "sleepy", "angry", "shock", "shy", "tea", "notebook", "wave",
        "jk_letter", "jk_sakura", "jk_wink", "jk_study", "jk_boba", "jk_shy", "jk_cheer", "jk_bye",
        "sam_ignite", "sam_thumbsup", "sam_ready", "sam_protect", "sam_question", "sam_cake", "sam_overheat", "sam_salute",
    ):
        assert sticker_id in prompt


def test_skill_index_files_exist_and_cover_merged_lore():
    skill = (CHARACTER / "SKILL.md").read_text(encoding="utf-8")
    expected_files = (
        "profile.md",
        "personality.md",
        "prompt.md",
        "interaction.md",
        "memory.md",
        "relations.md",
        "chronicle.md",
        "voice_lines.md",
        "conflicts.md",
    )
    for name in expected_files:
        assert f"`{name}`" in skill
        content = (CHARACTER / name).read_text(encoding="utf-8").strip()
        assert len(content) > 200

    attribution = (CHARACTER / "ATTRIBUTION.md").read_text(encoding="utf-8")
    assert "HeartEase1/firefly-skill" in attribution
    assert "Jestions-dev/Firefly-Memory-Bank" in attribution


def test_merged_38_canon_and_neutral_addressing_boundaries():
    memory = (CHARACTER / "memory.md").read_text(encoding="utf-8")
    chronicle = (CHARACTER / "chronicle.md").read_text(encoding="utf-8")
    voice_lines = (CHARACTER / "voice_lines.md").read_text(encoding="utf-8")
    conflicts = (CHARACTER / "conflicts.md").read_text(encoding="utf-8")
    interaction = (CHARACTER / "interaction.md").read_text(encoding="utf-8")

    for marker in ("记忆是梦的开场白", "AR-214", "名为‘活着’的死亡", "梦的谢幕", "治疗进展顺利", "直面自己的那一天"):
        assert marker in memory
    for marker in ("春日手信", "致开拓的你", "美梦与圣杯", "萤绒绒"):
        assert marker in chronicle
    for marker in ("关于大丽花", "银狼 LV.999", "千冶·刃", "其他角色眼中的流萤与萨姆"):
        assert marker in voice_lines
    for marker in ("3.8 终末真相", "时间线张力", "SP 新形态传闻", "称呼中性"):
        assert marker in conflicts

    assert "苏醒" in FIREFLY_CORE_IDENTITY
    assert "尚未明言根治" in FIREFLY_CORE_IDENTITY
    assert "星，今天想去哪" not in voice_lines
    assert "星，今天想去哪" not in interaction
