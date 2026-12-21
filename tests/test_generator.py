from __future__ import annotations

import random

from nsbot.learning.feedback import record_feedback
from nsbot.llm import LLMError, LLMResult
from nsbot.pipeline.emoji import KAOMOJI_BANK
from nsbot.pipeline.generate import generate_draft_for_post
from nsbot.store.db import session_scope
from nsbot.store.models import Draft, Feedback, Post
from nsbot.timeutil import utcnow_naive

from .conftest import add_comments, make_post


class FakeLLM:
    def __init__(self, replies, error: Exception | None = None):
        self.replies = replies
        self.error = error
        self.calls = []

    def chat_json(self, system, user, temperature=None, max_tokens=1600):
        self.calls.append({"system": system, "user": user, "temperature": temperature})
        if self.error:
            raise self.error
        return {"replies": self.replies}, LLMResult(text="{}", provider="fake", model="fake-model", latency_ms=1)


GOOD = {
    "text": "千兆够用就别折腾了",
    "archetype": "agree",
    "tone": "随意",
    "mood": "none",
    "confidence": 0.85,
}
GOOD2 = {
    "text": "升了也就测速爽一下",
    "archetype": "quip",
    "tone": "吐槽",
    "mood": "roast",
    "confidence": 0.8,
}
BAD_AI = {
    "text": "首先，需要考虑你的实际需求；其次，2000M 对大多数人来说意义不大；最后，希望对你有所帮助。",
    "archetype": "add_point",
    "tone": "正式",
    "mood": "none",
    "confidence": 0.9,
}
BAD_MD = {"text": "**建议**：\n- 千兆够用\n- 不必要升级", "archetype": "add_point", "tone": "", "mood": "none", "confidence": 0.9}
BAD_SAFETY = {"text": "需要的话可以加我微信 abcde123", "archetype": "add_point", "tone": "", "mood": "none", "confidence": 0.9}


def test_generate_picks_good_candidate(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=401, text="家里千兆宽带有必要升 2000M 吗，平时就刷视频。")
        add_comments(s, 401, ["千兆够用了", "没必要，钱多可以升"])
        s.flush()
        llm = FakeLLM([BAD_AI, BAD_MD, BAD_SAFETY, GOOD, GOOD2])
        out = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(1))
        assert out.status == "drafted" and out.draft_id
        d = s.get(Draft, out.draft_id)
        assert d.status == "pending_review"
        assert d.primary_text in ("千兆够用就别折腾了", "升了也就测速爽一下")
        assert d.final_text == d.primary_text  # kaomoji_probability=0
        assert d.ai_score < 0.35
        # 无效候选被记录在 rejected_candidates
        rejected = [c["text"] for c in d.score_detail["rejected_candidates"]]
        assert any(t.startswith("首先") for t in rejected)
        assert BAD_MD["text"] in rejected and BAD_SAFETY["text"] in rejected
        assert post.status == "drafted"
        assert len(llm.calls) == 1
        prompt = llm.calls[0]["system"] + llm.calls[0]["user"]
        assert "家里千兆宽带有必要升 2000M 吗" in prompt
        assert "千兆够用了" in prompt  # 已有回复进入上下文
        assert "不要" in prompt or "禁止" in prompt
        assert cfg.monitor.trigger_min_comments == 11


def test_generate_injects_feedback_suggestions(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=402, text="求推荐便宜小鸡")
        s.flush()
        record_feedback(s, cfg, draft=None, post_id=402, decision="rejected", reason_tag="太AI", suggestion="别再用“凑合”这个词了，太敷衍")
        s.flush()
        llm = FakeLLM([GOOD])
        out = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(2))
        assert out.status == "drafted"
        full = llm.calls[0]["system"] + llm.calls[0]["user"]
        assert "别再用“凑合”这个词了" in full
        assert "太AI" in full


def test_generate_drops_duplicate_of_existing_comments(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=403, text="千兆够用吗")
        add_comments(s, 403, ["千兆够用就别折腾了"])
        s.flush()
        llm = FakeLLM([GOOD, GOOD2, {"text": "千兆够用就别折腾了", "archetype": "agree", "mood": "none", "confidence": 0.9}])
        out = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(3))
        assert out.status == "drafted"
        d = s.get(Draft, out.draft_id)
        assert d.primary_text != "千兆够用就别折腾了"


def test_generate_all_bad_returns_skipped(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=404, text="随便聊聊")
        s.flush()
        llm = FakeLLM([BAD_AI, BAD_MD, BAD_SAFETY])
        out = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(4))
        assert out.status == "skipped" and out.reason == "no_viable_candidate"
        assert post.status == "skipped"
        assert len(llm.calls) == 2  # 重试一次更严格提示
        assert "更短、更口语" in llm.calls[1]["user"]


def test_generate_llm_error_keeps_post_eligible(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=405, text="随便聊聊")
        s.flush()
        llm = FakeLLM([], error=LLMError("all providers down"))
        out = generate_draft_for_post(s, cfg, llm, post)
        assert out.status == "error" and "llm_error" in out.reason
        assert post.status == "eligible"


def test_generate_auto_mode_and_kaomoji(db, cfg):
    engine, factory = db
    cfg.mode = "auto"
    cfg.generation.kaomoji_probability = 1.0
    with session_scope(factory) as s:
        post = make_post(s, post_id=406, text="今天机房又抽风了")
        s.flush()
        llm = FakeLLM([GOOD2])
        out = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(5))
        assert out.status == "drafted"
        d = s.get(Draft, out.draft_id)
        assert d.status == "approved" and d.reviewed_at is not None
        assert d.kaomoji in KAOMOJI_BANK["roast"] or d.kaomoji.startswith(":")
        assert d.final_text == f"{d.primary_text} {d.kaomoji}"


def test_generate_strips_trailing_punct_and_rejects_inner_punct(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=408, text="千兆宽带有必要升 2000M 吗，平时就刷视频。")
        s.flush()
        llm = FakeLLM([
            {"text": "确实，没必要", "archetype": "agree", "tone": "随意", "mood": "none", "confidence": 0.95},
            {"text": "加钱就没必要了。", "archetype": "agree", "tone": "随意", "mood": "none", "confidence": 0.8},
        ])
        out = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(9))
        assert out.status == "drafted"
        d = s.get(Draft, out.draft_id)
        assert d.primary_text == "加钱就没必要了"  # 句尾标点被去掉
        rejected = [c["text"] for c in d.score_detail["rejected_candidates"]]
        assert "确实，没必要" in rejected
        assert d.primary_text not in ("确实，没必要",)


def test_generate_respects_existing_draft(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=407, text="已有草稿")
        s.flush()
        llm = FakeLLM([GOOD])
        out1 = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(6))
        assert out1.status == "drafted"
        out2 = generate_draft_for_post(s, cfg, llm, post, rng=random.Random(6))
        assert out2.status == "deferred" and out2.reason.startswith("existing_draft")
        assert len(llm.calls) == 1
