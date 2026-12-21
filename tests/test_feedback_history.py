from __future__ import annotations

from types import SimpleNamespace

from nsbot.learning.corpus import rebuild_profiles
from nsbot.learning.feedback import build_feedback_prompt, digest_feedback, record_feedback
from nsbot.learning.history import _extract_list, _parse_comment_record, learn_history
from nsbot.llm import LLMResult
from nsbot.pipeline.style import retrieve_examples
from nsbot.store.db import session_scope
from nsbot.store.models import Feedback, StyleSample

from .conftest import make_post


def test_feedback_record_and_prompt(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        record_feedback(
            s, cfg, draft=None, post_id=1, decision="rejected",
            reason_tag="太长", suggestion="短一点，别超过十五个字", original_text="一条很长的候选回复",
        )
        prompt = build_feedback_prompt(s)
        assert "短一点" in prompt and "太长" in prompt
        assert "最近被拒绝的原因标签" in prompt


def test_feedback_digest_heuristic_and_apply(db, cfg, monkeypatch):
    engine, factory = db
    saved = {}
    monkeypatch.setattr(
        "nsbot.learning.feedback.save_yaml_config",
        lambda name, data: saved.update({name: data}),
    )
    with session_scope(factory) as s:
        record_feedback(s, cfg, draft=None, post_id=1, decision="rejected", reason_tag="太AI", suggestion="语气自然点")
        record_feedback(s, cfg, draft=None, post_id=1, decision="rejected", reason_tag="太长", suggestion="再短点")
    with session_scope(factory) as s:
        res = digest_feedback(s, cfg, llm=None, apply=False)
        assert res["ok"] and res["source"] == "heuristic"
        assert any("再短点" in n for n in res["proposal"]["notes"])
        assert any("AI" in a for a in res["proposal"]["avoid"])
        assert not res["applied"] and "feedback_rules.yaml" not in saved
    with session_scope(factory) as s:
        res2 = digest_feedback(s, cfg, llm=None, apply=True)
        assert res2["applied"] is True
        assert "feedback_rules.yaml" in saved
        assert all(fb.applied for fb in s.query(Feedback).all())
    # 再次 digest：没有新反馈
    with session_scope(factory) as s:
        res3 = digest_feedback(s, cfg, llm=None, apply=True)
        assert res3["ok"] is False


class FakeLLM:
    def chat_json(self, system, user, temperature=None, max_tokens=900):
        return {"avoid": ["避免太长的句子"], "prefer": ["更口语一点"], "notes": ["别用万能句式"]}, LLMResult(
            text="{}", provider="fake", model="fake", latency_ms=1
        )


def test_feedback_digest_llm(db, cfg, monkeypatch):
    engine, factory = db
    monkeypatch.setattr("nsbot.learning.feedback.save_yaml_config", lambda name, data: None)
    with session_scope(factory) as s:
        record_feedback(s, cfg, draft=None, post_id=1, decision="rejected", reason_tag="太AI", suggestion="太长太正式")
    with session_scope(factory) as s:
        res = digest_feedback(s, cfg, llm=FakeLLM(), apply=False)
        assert res["source"] == "llm" and res["proposal"]["avoid"] == ["避免太长的句子"]


def test_corpus_samples_profiles_and_retrieval(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        post = make_post(s, post_id=2001, title="千兆宽带有必要升 2000M 吗", text="平时就刷视频")
        s.flush()
        from nsbot.learning.corpus import add_style_sample

        texts = ["千兆够用了，升了也是测速用", "没必要，钱多可以升", "看需求，家里人多就升", "先把路由器换了再说"]
        for i, t in enumerate(texts):
            assert add_style_sample(s, source="community", post_id=2001, comment_id=9000 + i, md=t, category="日常")
        assert not add_style_sample(s, source="community", post_id=2001, comment_id=9000, md="重复的")
        assert not add_style_sample(s, source="community", post_id=2001, comment_id=9001, md="https://example.com 链接")
        assert not add_style_sample(s, source="community", post_id=2001, comment_id=9002, md="啊")
        s.flush()
        prof = rebuild_profiles(s)
        assert prof["community"]["count"] == 4
        assert prof["community"]["length"]["median"] > 0
        assert prof["default"]["basis"] == "community"
        ex = retrieve_examples(s, post_title=post.title, post_text=post.text, exclude_texts=["没必要，钱多可以升"], k=3)
        assert len(ex) >= 2
        assert all(x["text"] != "没必要，钱多可以升" for x in ex)
        assert all(x["source"] == "community" for x in ex)


def test_history_response_parsing():
    shapes = [
        {"success": True, "detail": [{"commentId": 1, "postId": 2, "markdown": "挺好", "time": {"createdDate": "2026-12-20T00:00:00.000Z"}}]},
        {"success": True, "data": {"comments": [{"id": 3, "post_id": 4, "content": "还行"}]}},
        {"success": True, "list": [{"comment_id": 5, "topicId": 6, "text": "可以"}]},
    ]
    for data in shapes:
        items = _extract_list(data)
        assert len(items) == 1
        parsed = _parse_comment_record(items[0])
        assert parsed and parsed["markdown"] and parsed["comment_id"]
    assert _parse_comment_record({"content": ""}) is None


class FakeResp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class FakeHistoryClient:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def check_login(self):
        return SimpleNamespace(logged_in=True, uid=777, name="tester", detail="ok")

    def _request(self, method, url, **kwargs):
        self.calls.append(url)
        page = 1
        if "page=" in url:
            page = int(url.split("page=")[-1])
        return FakeResp(self.pages.get(page, {"success": True, "detail": []}))


def test_learn_history_flow(db, cfg):
    engine, factory = db
    pages = {
        1: {"success": True, "detail": [
            {"commentId": 11, "postId": 1001, "markdown": "这机器还行，凑合能用", "time": {"createdDate": "2026-12-20T01:02:03.000Z"}},
            {"commentId": 12, "postId": 1001, "markdown": "别折腾了", "time": {"createdDate": "2026-12-20T02:00:00.000Z"}},
        ]},
        2: {"success": True, "detail": []},
    }
    client = FakeHistoryClient(pages)
    with session_scope(factory) as s:
        stats = learn_history(s, cfg, client, pages=5)
        assert stats["added"] == 2 and stats["pages"] == 2 and stats["error"] == ""
        assert stats["profile"]["own"] == 2
        own = s.query(StyleSample).filter_by(source="own").all()
        assert {o.comment_id for o in own} == {11, 12}
        assert s.query(StyleSample).filter_by(source="own", comment_id=11).one().text == "这机器还行，凑合能用"
    # 同一批再次学习不重复入库
    with session_scope(factory) as s:
        stats2 = learn_history(s, cfg, client, pages=1)
        assert stats2["added"] == 0
