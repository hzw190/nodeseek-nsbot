from __future__ import annotations

from nsbot.config import GenerationCfg, load_persona
from nsbot.pipeline.ai_taste import score_ai_taste
from nsbot.pipeline.dedupe import is_near_duplicate, normalize_reply_text
from nsbot.pipeline.safety import check_post_safety, check_reply_safety
from nsbot.pipeline.select import evaluate_post
from nsbot.pipeline.timing import effective_daily_limit, stable_jitter_seconds
from datetime import date

from .conftest import make_post


def test_good_human_replies_pass():
    cfg = GenerationCfg()
    persona = load_persona()
    for text in ["装个宝塔凑合用呗", "够用就别升了", "这价格不如加钱上独服", "千兆够用了", "1G 跑个博客还行"]:
        r = score_ai_taste(text, cfg, persona)
        assert r.score < cfg.ai_taste_soft_threshold, (text, r)
        assert not r.rejected and not r.blocking


def test_single_short_sentence_no_punctuation_rules():
    cfg = GenerationCfg()
    persona = load_persona()
    # 任何标点（尤其是“XXX，XXX”两句结构）都直接阻断
    for text in ["确实，没必要", "装个宝塔吧。", "先收个S3+看看：稳", "真的吗？", "加钱上独服，稳一点", "行（bushi）"]:
        r = score_ai_taste(text, cfg, persona)
        assert r.rejected and "punctuation" in r.blocking, (text, r)
    # 超过单句长度上限也阻断
    r = score_ai_taste("千" * (cfg.max_length_chars + 1), cfg, persona)
    assert r.rejected and "too_long" in r.blocking
    # 无标点单短句可以通过
    r = score_ai_taste("先收个S3+试水呗", cfg, persona)
    assert not r.rejected and not r.blocking


def test_ai_like_replies_rejected():
    cfg = GenerationCfg()
    persona = load_persona()
    bad = [
        "首先，你可以考虑安装宝塔面板；其次，需要注意内存占用；最后，希望对你有所帮助。",
        "**建议**：\n- 可以装宝塔\n- 可以装 Docker",
        "总的来说，1核1G 足够运行轻量级服务，但需要综合考虑内存因素。",
        "作为一个AI，我认为这个方案不错 https://example.com",
        "不仅便宜而且稳定，既适合新手又适合老手。",
    ]
    for text in bad:
        r = score_ai_taste(text, cfg, persona)
        assert r.rejected, (text, r)
        assert r.score >= cfg.ai_taste_threshold or r.blocking


def test_persona_avoid_words():
    persona = {"avoid_words": ["鸡腿"]}
    r = score_ai_taste("这波赚了鸡腿", GenerationCfg(), persona)
    assert any(f["k"] == "avoid_word" for f in r.flags)
    assert r.score >= 0.30


def test_dedupe_similarity():
    cfg = GenerationCfg()
    existing = ["装个宝塔凑合用呗", "够用就别升了"]
    assert is_near_duplicate("装个宝塔凑合用呗", existing, cfg).duplicate
    assert is_near_duplicate("装个宝塔凑合用吧", existing, cfg).duplicate
    assert not is_near_duplicate("这价格不如直接上独服", existing, cfg).duplicate
    assert normalize_reply_text("装个宝塔！(≧▽≦) :xhj024:") == "装个宝塔"


def test_safety_filters():
    interests = {
        "sensitive_keywords": ["政治", "开盒"],
        "risky_topics": ["纠纷", "交易"],
        "keywords": {"exclude": ["抽奖"]},
        "boards": {"exclude": ["交易"]},
    }
    assert not check_reply_safety("加我微信 abc12345", interests).ok
    assert not check_reply_safety("看这里 https://x.com", interests).ok
    assert not check_reply_safety("这个话题涉及政治", interests).ok
    assert check_reply_safety("装个宝塔凑合用", interests).ok
    assert not check_reply_safety("", interests).ok

    class P:
        title = "求推荐"
        text = "有没有便宜的"
        category = "日常"

    assert check_post_safety(P(), interests).ok
    P.text = "出个机器，有纠纷"
    assert not check_post_safety(P(), interests).ok


def test_select_rules(cfg, db):
    engine, factory = db
    from nsbot.store.db import session_scope

    with session_scope(factory) as s:
        p = make_post(s, post_id=1, comment_count=11, page_count=2, floor_count=11)
        s.flush()
        r = evaluate_post(p, cfg)
        assert r.ok, r.reasons
        # 置顶 / 板块 / 作者冷却 / 敏感
        p.pinned = True
        assert not evaluate_post(p, cfg).ok
        p.pinned = False
        p.category = "交易"
        p.category_key = "trade"
        assert any("board_excluded" in x for x in evaluate_post(p, cfg).reasons)
        p.category = "日常"
        p.category_key = "daily"
        assert any("author_cooldown" in x for x in evaluate_post(p, cfg, recently_replied_uids={5566}).reasons)
        assert any("own_post" in x for x in evaluate_post(p, cfg, own_uid=5566).reasons)
        p.title = "随便聊聊政治"
        assert any("safety" in x for x in evaluate_post(p, cfg).reasons)


def test_select_never_randomly_skipped(cfg, db):
    engine, factory = db
    from nsbot.store.db import session_scope

    with session_scope(factory) as s:
        p = make_post(s, post_id=2)
        s.flush()
        for _ in range(5):
            r = evaluate_post(p, cfg)
            assert r.ok, r.reasons


def test_timing_helpers():
    assert stable_jitter_seconds("trigger", 123, bounds=[30, 180]) == stable_jitter_seconds("trigger", 123, bounds=[30, 180])
    assert 30 <= stable_jitter_seconds("trigger", 123, bounds=[30, 180]) <= 180

    class C:
        class limits:
            daily_publish_limit = 50
            class ramp:
                enabled = True
                steps = [type("S", (), {"from_day": 1, "limit": 3})(), type("S", (), {"from_day": 4, "limit": 10})()]

        class site:
            timezone = "Asia/Shanghai"

        class monitor:
            trigger_min_comments = 11

    c = C()
    start = date(2026, 1, 1)
    assert effective_daily_limit(c, start, date(2026, 1, 1)) == 3
    assert effective_daily_limit(c, start, date(2026, 1, 3)) == 3
    assert effective_daily_limit(c, start, date(2026, 1, 4)) == 10
    assert effective_daily_limit(c, start, date(2026, 2, 1)) == 10
