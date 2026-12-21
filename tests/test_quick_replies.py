from __future__ import annotations

import random
import re

from nsbot.pipeline.quick_replies import classify_group, generate_quick_reply, load_quick_config

PUNCT_RE = re.compile(r"[，,。.；;！!？?、…~～:：()（）\[\]【】「」『』\"'“”‘’]")
STICKER_RE = re.compile(r":[a-z]{1,8}\d{1,5}:")


def _core(text: str) -> str:
    return STICKER_RE.sub("", text).replace(" ", "")


def test_cache_isolation_and_live_changes(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("words: [one]", encoding="utf-8")
    load_quick_config(path)["words"].clear()
    assert load_quick_config(path)["words"] == ["one"]
    path.write_text("words: [two]", encoding="utf-8")
    assert load_quick_config(path)["words"] == ["two"]


def test_quick_config_integrity():
    cfg = load_quick_config()
    assert cfg["enabled"] is True
    assert abs(float(cfg["sticker_probability"]) - 0.25) < 1e-9
    assert set(cfg["groups"]) == {"confused", "speechless", "happy", "agree", "melon", "warn", "roast"}
    seen: set[str] = set()
    expected_stickers = {
        "confused": [":ac1007:", ":xhj024:", ":xhj022:"],
        "speechless": [":xhj017:", ":ac1012:", ":xhj024:", ":ac1024:"],
        "happy": [":xhj008:", ":ac1011:", ":xhj029:", ":xhj007:"],
        "agree": [":xhj027:", ":ac10:", ":xhj001:", ":xhj019:", ":ac1030:"],
        "melon": [":ac01:", ":ac1003:", ":xhj014:"],
        "warn": [":xhj009:", ":ac1006:", ":ac1014:", ":xhj031:"],
        "roast": [":xhj026:", ":xhj015:", ":ac1015:", ":ac1033:"],
    }
    for gid, g in cfg["groups"].items():
        assert g["stickers"] == expected_stickers[gid]
        assert g["phrases"], gid
        for p in g["phrases"]:
            assert p not in seen, f"duplicate phrase {p} in {gid}"
            seen.add(p)
            assert not PUNCT_RE.search(p), f"phrase has punctuation: {gid} {p}"
        for p in g.get("fallback_phrases", []):
            assert p in g["phrases"], f"fallback phrase not in group: {gid} {p}"
            assert not PUNCT_RE.search(p)
    assert len(seen) >= 200


def test_local_classifier_high_precision_examples():
    samples = [
        ("这个黑话什么意思 看不懂", "有没有人解释一下这个术语", "日常", "confused"),
        ("这波降智太离谱了直接翻车", "无语了真的服了", "日常", "speechless"),
        ("笑死 这节目效果太多了", "好活当赏 太抽象了", "日常", "happy"),
        ("分享一个免费的测评工具真的很好用", "很稳定性价比很高 推荐", "测评", "agree"),
        ("听说后续有大反转 实锤爆料来了", "网传内部消息 吃瓜", "情报", "melon"),
        ("提醒大家注意这个漏洞 千万别买", "容易被盗号 避坑慎入", "技术", "warn"),
        ("这不就是智商税吗 营销水军太多了", "套路太深 割韭菜", "日常", "roast"),
    ]
    for title, content, cat, expected in samples:
        gid, score, scores, high_conf, reason = classify_group(title, content, cat)
        assert gid == expected and high_conf, (title, gid, expected, scores, reason)


def test_classifier_question_and_category_fallback():
    gid, score, scores, high_conf, reason = classify_group("请问大佬们这个怎么选比较稳", "有没有推荐", "日常")
    assert gid == "warn" and not high_conf and reason == "question_fallback"
    gid, score, scores, high_conf, reason = classify_group("随便聊聊今天的见闻", "没什么特别的", "日常")
    assert gid == "confused" and not high_conf and reason.startswith("category_fallback")
    gid, score, scores, high_conf, reason = classify_group("NodeSeek Desk 更新", "一个小工具", "技术")
    assert gid == "warn" and not high_conf and reason.startswith("category_fallback")


def test_quick_reply_format_sticker_probability_and_no_kaomoji():
    cfg = load_quick_config()
    q_no = generate_quick_reply(
        title="这波降智太离谱了直接翻车", content="无语了真的服了", category="日常",
        rng=random.Random(1), sticker_probability=0.0,
    )
    assert q_no and q_no.group == "speechless"
    assert q_no.text == q_no.word and q_no.sticker == ""
    assert q_no.word in cfg["groups"]["speechless"]["phrases"]

    q_yes = generate_quick_reply(
        title="这个黑话什么意思 看不懂", content="有没有人解释一下", category="日常",
        rng=random.Random(2), sticker_probability=1.0,
    )
    assert q_yes and q_yes.group == "confused" and q_yes.sticker
    assert q_yes.sticker in cfg["groups"]["confused"]["stickers"]
    assert q_yes.text == f"{q_yes.word} {q_yes.sticker}"
    # 去掉站内表情代码后，正文无任何标点（不含颜文字）
    assert not PUNCT_RE.search(_core(q_yes.text))
    # 默认概率就是 0.25：统计 2000 次明显在 25% 附近
    rng = random.Random(42)
    hits = 0
    for _ in range(2000):
        q = generate_quick_reply(
            title="这个黑话什么意思 看不懂", content="", category="日常", rng=rng
        )
        hits += bool(q and q.sticker)
    assert 400 <= hits <= 600, hits


def test_quick_reply_avoids_recent_and_avoid_words():
    cfg = {
        "enabled": True,
        "sticker_probability": 0.0,
        "classifier": {
            "title_weight": 2.0, "content_weight": 1.0, "category_weight": 1.0, "comment_weight": 0.2,
            "min_score": 1.0, "min_margin": 0.5, "question_regex": "",
            "fallback_by_category": {}, "default_group": "g",
        },
        "groups": {
            "g": {
                "name": "test", "stickers": [":ac1007:"],
                "keywords": {"看不懂": 3},
                "fallback_phrases": ["词甲", "词乙", "词丙"],
                "phrases": ["词甲", "词乙", "词丙"],
            }
        },
    }
    q = generate_quick_reply(
        title="完全看不懂", content="", category="", config=cfg, rng=random.Random(0),
        recent_texts=["词甲", "词乙"], exclude_texts=[],
    )
    assert q and q.word == "词丙"
    q2 = generate_quick_reply(
        title="完全看不懂", content="", category="", config=cfg, rng=random.Random(0),
        recent_texts=[], avoid_words=["词甲", "词乙"],
    )
    assert q2 and q2.word == "词丙"
    # 禁用配置时返回 None
    assert generate_quick_reply(title="完全看不懂", content="", config={**cfg, "enabled": False}) is None
