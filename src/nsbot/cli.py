"""nsbot 命令行入口（Typer）。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .config import AppConfig, load_app_config
from .logging_setup import setup_logging

app = typer.Typer(
    add_completion=False, no_args_is_help=True, pretty_exceptions_show_locals=False,
    help="NodeSeek 自动回帖助手（默认逐条审核，不点不发）",
)
learn_app = typer.Typer(help="学习语料：本人历史回帖 / 社区回复 / 站内表情目录")
feedback_app = typer.Typer(help="查看与归纳“不发+建议”反馈")
app.add_typer(learn_app, name="learn")
app.add_typer(feedback_app, name="feedback")

console = Console()


def _utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def _cfg(config: str | None = None, *, setup_log: bool = True) -> AppConfig:
    _utf8_stdio()
    cfg = load_app_config(config)
    cfg.ensure_dirs()
    if setup_log:
        setup_logging(cfg.log_dir)
    return cfg


def _db(cfg: AppConfig):
    from .db import create_db_engine, init_db, make_session_factory

    engine = create_db_engine(cfg.db_path)
    init_db(engine)
    return engine, make_session_factory(engine)


CONFIG_OPT = typer.Option(None, "--config", "-c", help="配置文件路径（默认 config/default.yaml）")


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------

@app.command("init-db")
def cmd_init_db(config: str | None = CONFIG_OPT):
    """初始化 SQLite 数据库。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    console.print(f"[green]数据库已初始化[/green] {cfg.db_path}")
    engine.dispose()


@app.command("doctor")
def cmd_doctor(config: str | None = CONFIG_OPT):
    """检查依赖、配置、数据库、登录态、LLM 网关与语料。"""
    cfg = _cfg(config)
    ok_all = True
    table = Table(title="nsbot doctor", show_lines=False)
    table.add_column("检查项")
    table.add_column("结果")
    table.add_column("说明")

    # Python / 依赖
    pyver = sys.version.split()[0]
    table.add_row("Python", "OK" if sys.version_info >= (3, 12) else "WARN", pyver + f" ({sys.executable})")

    # 数据库
    try:
        engine, factory = _db(cfg)
        table.add_row("SQLite", "OK", str(cfg.db_path))
    except Exception as e:  # noqa: BLE001
        ok_all = False
        table.add_row("SQLite", "FAIL", f"{type(e).__name__}: {e}")
        engine = factory = None

    # Playwright Chromium
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = p.chromium.executable_path
            exists = os.path.exists(exe)
        table.add_row("Chromium", "OK" if exists else "FAIL", exe if exists else f"未找到，请运行 uv run playwright install chromium ({exe})")
        if not exists:
            ok_all = False
    except Exception as e:  # noqa: BLE001
        ok_all = False
        table.add_row("Chromium", "FAIL", f"{type(e).__name__}: {e}")

    # 配置文件
    table.add_row(
        "配置",
        "OK",
        f"mode={cfg.mode} · 触发 {cfg.monitor.trigger_min_comments} 楼/第 {cfg.monitor.trigger_min_pages} 页 · 每日上限 {cfg.limits.daily_publish_limit}（草稿 {cfg.limits.daily_draft_limit}）",
    )

    # LLM
    from .llm import LLMClient

    try:
        with LLMClient(cfg) as llm:
            health = llm.health()
        if not health:
            ok_all = False
            table.add_row("LLM", "FAIL", "没有可用 provider（检查配置与 .env）")
        for h in health:
            status = "OK" if h.get("ok") and h.get("model_listed") is not False else ("WARN" if h.get("ok") else "FAIL")
            if status == "FAIL":
                ok_all = False
            desc = f"{h.get('model')} @ {h.get('base_url')}"
            if h.get("ok") and h.get("model_listed") is False:
                desc += "（/models 未列出该模型，但可能仍可调用）"
            if h.get("error"):
                desc += f" | {h.get('error')}"
            table.add_row(f"LLM:{h.get('name')}", status, desc)
    except Exception as e:  # noqa: BLE001
        ok_all = False
        table.add_row("LLM", "FAIL", f"{type(e).__name__}: {e}")

    # 登录态
    from .client import NodeSeekClient

    try:
        client = NodeSeekClient(cfg)
        st = client.check_login()
        table.add_row(
            "NodeSeek 登录",
            "OK" if st.logged_in else "WARN",
            f"{st.name or '-'} (uid={st.uid}) · {st.detail}" if st.logged_in else f"{st.detail} → 用 Cookie-Editor 导出并运行 uv run nsbot import-cookies --browser chrome",
        )
    except Exception as e:  # noqa: BLE001
        table.add_row("NodeSeek 登录", "WARN", f"{type(e).__name__}: {e}")

    # 数据摘要
    if factory is not None:
        from sqlalchemy import func, select

        from .db import session_scope
        from .models import Comment, Draft, Post, Sticker, StyleSample

        with session_scope(factory) as session:
            posts = session.execute(select(func.count(Post.id))).scalar_one()
            watching = session.execute(select(func.count(Post.id)).where(Post.status == "watching")).scalar_one()
            eligible = session.execute(select(func.count(Post.id)).where(Post.status == "eligible")).scalar_one()
            pending = session.execute(select(func.count(Draft.id)).where(Draft.status == "pending_review")).scalar_one()
            stickers = session.execute(select(func.count(Sticker.id))).scalar_one()
            own = session.execute(select(func.count(StyleSample.id)).where(StyleSample.source == "own")).scalar_one()
            comm = session.execute(select(func.count(StyleSample.id)).where(StyleSample.source == "community")).scalar_one()
            comments = session.execute(select(func.count(Comment.id))).scalar_one()
        table.add_row("数据", "OK", f"posts={posts}（watching {watching} / eligible {eligible}）comments={comments} 待审={pending}")
        table.add_row("语料", "OK" if stickers or own or comm else "INFO", f"表情={stickers} · 本人回帖={own} · 社区样本={comm}")
        engine.dispose()

    console.print(table)
    if ok_all:
        console.print("[green]核心检查通过。[/green] 下一步：uv run nsbot check-login → uv run nsbot run")
    else:
        console.print("[red]有检查项失败，请按上表修复后重试。[/red]")
        raise typer.Exit(code=1)


@app.command("check-login")
def cmd_check_login(config: str | None = CONFIG_OPT):
    """检查当前保存的登录态。"""
    cfg = _cfg(config)
    from .client import NodeSeekClient

    st = NodeSeekClient(cfg).check_login()
    console.print(("✅ " if st.logged_in else "❌ ") + f"logged_in={st.logged_in} name={st.name!r} uid={st.uid} detail={st.detail}")
    if not st.logged_in:
        raise typer.Exit(code=1)


@app.command("checkin")
def cmd_checkin(
    config: str | None = CONFIG_OPT,
    fixed: bool = typer.Option(False, "--fixed", help="固定 5 鸡腿签到（默认按配置使用随机鸡腿 / 试试手气）"),
    status: bool = typer.Option(False, "--status", help="只查询今日签到状态，不执行签到"),
):
    """NodeSeek 每日签到（默认随机鸡腿；常驻 run 也会在设定时间自动签到）。"""
    cfg = _cfg(config)
    from .client import NodeSeekClient

    client = NodeSeekClient(cfg)
    if status:
        try:
            board = client.attendance_status()
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]查询签到状态失败：{type(e).__name__}: {e}[/red]")
            raise typer.Exit(code=1)
        record = board.get("record")
        if record:
            from .pipeline.checkin import record_gain

            gain = record_gain(record)
            suffix = f"，获得鸡腿 {gain} 个" if gain is not None else ""
            console.print(f"[green]今日已签到[/green]{suffix}，当前排名第 {board.get('order')}")
        else:
            mode = "随机鸡腿" if cfg.checkin.random else "固定 5 鸡腿"
            console.print(
                f"[yellow]今日还未签到[/yellow]（自动签到：{'开启' if cfg.checkin.enabled else '关闭'}，"
                f"每天 {cfg.checkin.time}，{mode}）"
            )
        return

    engine, factory = _db(cfg)
    from .pipeline.checkin import run_checkin

    try:
        res = run_checkin(cfg, factory, client, force=True, random_mode=False if fixed else None)
    finally:
        engine.dispose()
    if res is None:
        console.print("[yellow]未执行签到[/yellow]")
        raise typer.Exit(code=1)
    mode = "随机鸡腿" if res.random_mode else "固定鸡腿"
    if res.status == "done":
        parts = [f"[green]签到成功[/green]（{mode}）：{res.message}"]
        if res.gain is not None:
            parts.append(f"获得鸡腿 {res.gain} 个")
        if res.coin is not None:
            parts.append(f"当前鸡腿 {res.coin}")
        if res.order is not None:
            parts.append(f"今日排名第 {res.order}")
        console.print("，".join(parts))
    elif res.status == "already":
        console.print(f"[green]今日已签到[/green]（{mode}）：{res.message}")
    else:
        console.print(f"[red]签到失败[/red]（{mode}）：{res.message}")
        raise typer.Exit(code=1)


@app.command("import-cookies")
def cmd_import_cookies(
    config: str | None = CONFIG_OPT,
    clipboard: bool = typer.Option(True, "--clipboard/--no-clipboard", help="从剪贴板读取（默认）；复制后直接运行本命令"),
    file: str | None = typer.Option(None, "--file", "-f", help="从文本文件读取（替代剪贴板）"),
    browser: str | None = typer.Option(None, "--browser", help="你在哪个浏览器登录的：chrome 或 edge（用于同步 UA 以匹配 cf_clearance）"),
):
    """导入用 Cookie-Editor 扩展从自己浏览器导出的 NodeSeek Cookie（不打印 cookie 值）。

    在已登录的 NodeSeek 标签页打开 Cookie-Editor → Export → Header String 或 JSON，
    复制后运行本命令（默认从剪贴板读取）；也可以用 --file 指定保存的文本文件。
    """
    cfg = _cfg(config)
    text = ""
    if file:
        raw = Path(file).read_bytes()
        for enc in ("utf-8-sig", "utf-16", "utf-8", "gbk"):
            try:
                text = raw.decode(enc)
                break
            except Exception:  # noqa: BLE001
                continue
    elif clipboard:
        import subprocess

        try:
            r = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                capture_output=True,
                timeout=15,
            )
            text = (r.stdout or b"").decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]读取剪贴板失败：{e}[/red]")
            raise typer.Exit(code=1)
    else:
        console.print("[yellow]请使用 --clipboard 或 --file 提供 cookie 文本[/yellow]")
        raise typer.Exit(code=1)

    from .client import NodeSeekClient
    from .cookie_import import detect_browser_ua, import_cookie_text

    ua = detect_browser_ua(browser) if browser else None
    if browser and not ua:
        console.print(f"[yellow]未能自动识别 {browser} 的版本，将使用已有/默认 UA（可用 --browser chrome|edge 或忽略）[/yellow]")
    try:
        info = import_cookie_text(cfg, text, ua=ua)
    except Exception as e:  # noqa: BLE001
        console.print(f"[red]导入失败：{e}[/red]")
        raise typer.Exit(code=1)
    console.print(
        f"已导入 {info['count']} 个 cookie（{', '.join(info['names'][:12])}{'…' if info['count'] > 12 else ''}），"
        f"cf_clearance={'有' if info['has_cf_clearance'] else '无'}，UA={'已同步' if info['ua_from_text'] else '使用已有/默认'}"
    )
    missing = info.get("missing_required") or []
    if missing:
        console.print(
            f"[yellow]提示：缺少常见登录 Cookie：{', '.join(missing)}。"
            "请在已登录的 NodeSeek 标签页用 Cookie-Editor 重新导出 Header String 或 JSON，不要复制未登录首页的 Cookie。[/yellow]"
        )
    try:
        st = NodeSeekClient(cfg).check_login()
    except Exception as e:  # noqa: BLE001
        console.print(f"[yellow]登录态检查异常：{type(e).__name__}: {e}[/yellow]")
        raise typer.Exit(code=1)
    if st.logged_in:
        console.print(f"[green]登录成功[/green]：{st.name} (uid={st.uid}) · 会话已保存，可以继续 nsbot run / learn history")
    else:
        console.print(f"[yellow]已保存，但登录态检查未通过：{st.detail}[/yellow]")
        console.print(
            "[yellow]请确认：① 浏览器里已登录成功且 Cookie 未过期；② 复制的是带 cf_clearance 的完整 Cookie；"
            "③ 导出方式选 Header String 或 JSON，且 --browser 与登录时使用的浏览器一致；④ 代理节点/IP 与登录时一致。[/yellow]"
        )
        raise typer.Exit(code=2)


# ---------------------------------------------------------------------------
# 抓取 / 生成
# ---------------------------------------------------------------------------

@app.command("scan")
def cmd_scan(
    config: str | None = CONFIG_OPT,
    once: bool = typer.Option(True, "--once/--loop", help="抓一轮（默认）或循环抓取（仅监测，不生成不发布）"),
    pages: int = typer.Option(1, help="抓取新帖子列表页数（1 页=约100帖）"),
    interval: int = typer.Option(90, help="--loop 时的轮询间隔秒"),
):
    """抓取“新评论”列表并更新观察状态/触发（不生成草稿、不发布）。"""
    import time

    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .pipeline.discover import discover_feed
    from .pipeline.discover import process_watch_candidates
    from .client import NodeSeekClient
    from .db import session_scope

    client = NodeSeekClient(cfg)
    while True:
        with session_scope(factory) as session:
            try:
                res = discover_feed(session, cfg, client, max_pages=pages)
                console.print(f"发现：抓取 {res.fetched} 条，新帖 {res.new_posts}，更新 {res.updated}")
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]抓取失败：{type(e).__name__}: {e}[/red]")
            try:
                wr = process_watch_candidates(session, cfg, client)
                console.print(f"观察：检查 {wr.checked} 帖，触发 {len(wr.triggered)} 帖 {wr.triggered[:10]}，跳过 {len(wr.skipped)}，错误 {len(wr.errors)}")
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]观察失败：{type(e).__name__}: {e}[/red]")
        if once:
            break
        time.sleep(max(10, interval))
    engine.dispose()


@app.command("draft")
def cmd_draft(
    config: str | None = CONFIG_OPT,
    post_id: int | None = typer.Option(None, "--post-id", help="只为指定帖子生成（调试用，忽略抖动与状态限制）"),
    once: bool = typer.Option(True, help="处理当前到期帖子后退出"),
):
    """对已触发（eligible）的帖子生成待审核草稿（不会发布）。"""
    from .llm import LLMClient
    from .pipeline.runner import Runner
    from .db import session_scope
    from .models import Post
    from .util import utcnow_naive

    cfg = _cfg(config)
    engine, factory = _db(cfg)
    if post_id is not None:
        from .pipeline.generate import generate_draft_for_post
        from .pipeline.select import evaluate_post

        with session_scope(factory) as session:
            post = session.get(Post, post_id)
            if post is None:
                console.print(f"[red]数据库里没有帖子 {post_id}，先运行 nsbot scan[/red]")
                raise typer.Exit(code=1)
            sel = evaluate_post(post, cfg)
            if not sel.ok:
                console.print(f"[yellow]筛选未通过：{sel.reasons}（加 --post-id 仍尝试生成）[/yellow]")
            if post.status not in ("eligible", "watching"):
                console.print(f"[yellow]当前状态为 {post.status}，调试模式继续生成[/yellow]")
            with LLMClient(cfg) as llm:
                try:
                    out = generate_draft_for_post(session, cfg, llm, post, force=True)
                except Exception as e:  # noqa: BLE001
                    console.print(f"[red]生成失败：{type(e).__name__}: {e}[/red]")
                    raise typer.Exit(code=1)
            if out.draft_id:
                from .models import Draft

                draft = session.get(Draft, out.draft_id)
                console.print(f"[green]已生成草稿[/green] {draft.id}\n  文案：{draft.final_text}\n  AI味：{draft.ai_score:.2f} · {draft.reason}")
            else:
                console.print(f"[yellow]未生成：{out.status} {out.reason}[/yellow]")
    else:
        with LLMClient(cfg) as llm:
            runner = Runner(cfg, factory, llm=llm)
            runner._generate_due()
        console.print("已处理到期帖子；请打开控制台查看草稿（uv run nsbot ui）。")
    engine.dispose()


# ---------------------------------------------------------------------------
# 学习
# ---------------------------------------------------------------------------

@learn_app.command("history")
def cmd_learn_history(
    config: str | None = CONFIG_OPT,
    pages: int = typer.Option(5, help="抓取本人历史回帖页数（每页约 10–20 条）"),
):
    """抓取本人账号的历史回帖，生成风格画像。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .learn import learn_history
    from .client import NodeSeekClient
    from .db import session_scope

    with session_scope(factory) as session:
        try:
            stats = learn_history(session, cfg, NodeSeekClient(cfg), pages=pages)
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]学习失败：{type(e).__name__}: {e}[/red]")
            raise typer.Exit(code=1)
    console.print("[green]本人历史回帖学习完成[/green]")
    console.print_json(json.dumps(stats, ensure_ascii=False, default=str))
    if stats.get("error"):
        console.print(f"[yellow]提示：{stats['error']}[/yellow]")
        if stats.get("raw_shape"):
            console.print(f"[yellow]接口返回结构：{stats['raw_shape']}（可把 data/debug/history_raw.json 发给开发者适配）[/yellow]")
    engine.dispose()


@learn_app.command("community")
def cmd_learn_community(
    config: str | None = CONFIG_OPT,
    limit: int = typer.Option(25, help="最多学习多少个帖子（每帖最多 2 页回复）"),
    pages: int = typer.Option(2, help="每帖最多抓取评论页数"),
):
    """低频采集公开帖子里的真实回复，更新社区风格画像。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .learn import learn_community
    from .client import NodeSeekClient
    from .db import session_scope

    with session_scope(factory) as session:
        stats = learn_community(session, cfg, NodeSeekClient(cfg), max_posts=limit, max_pages=pages)
    console.print("[green]社区语料学习完成[/green]")
    console.print_json(json.dumps(stats, ensure_ascii=False, default=str))
    engine.dispose()


@learn_app.command("stickers")
def cmd_learn_stickers(config: str | None = CONFIG_OPT):
    """同步站内表情目录（从站点 markdownEditor JS 提取）。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .learn import apply_curated_tags, sync_sticker_catalog
    from .client import NodeSeekClient
    from .db import session_scope

    with session_scope(factory) as session:
        try:
            res = sync_sticker_catalog(session, cfg, NodeSeekClient(cfg, use_cookies=True))
            tagged = apply_curated_tags(session)
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]同步失败：{type(e).__name__}: {e}[/red]")
            raise typer.Exit(code=1)
    console.print(f"[green]表情目录已同步[/green]：分组 {res.groups}，总数 {res.total}，人工标签补齐 {tagged}")
    console.print("提示：站内表情需带 tags 才会被自动挑选；当前若为空，生成时会使用本地颜文字（ASCII kaomoji）。")
    engine.dispose()


# ---------------------------------------------------------------------------
# 反馈
# ---------------------------------------------------------------------------

@feedback_app.command("list")
def cmd_feedback_list(config: str | None = CONFIG_OPT, limit: int = typer.Option(20, help="条数")):
    """查看最近的反馈记录。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .learn import recent_feedback
    from .db import session_scope

    with session_scope(factory) as session:
        rows = recent_feedback(session, limit)
        table = Table(title="最近反馈")
        table.add_column("时间")
        table.add_column("决定")
        table.add_column("原因")
        table.add_column("建议")
        table.add_column("原候选")
        for r in rows:
            table.add_row(
                r.created_at.strftime("%m-%d %H:%M") if r.created_at else "",
                r.decision,
                r.reason_tag,
                (r.suggestion or "")[:60],
                (r.original_text or "")[:40],
            )
        console.print(table)
    engine.dispose()


@feedback_app.command("digest")
def cmd_feedback_digest(
    config: str | None = CONFIG_OPT,
    apply: bool = typer.Option(False, "--apply", help="确认写入 config/feedback_rules.yaml 并标记已归纳"),
    no_llm: bool = typer.Option(False, "--no-llm", help="不使用 LLM，仅用规则归纳"),
):
    """把你的拒绝原因与建议归纳为规则，之后生成会避开同样的问题。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .learn import digest_feedback
    from .llm import LLMClient
    from .db import session_scope

    llm = None if no_llm else LLMClient(cfg)
    try:
        with session_scope(factory) as session:
            res = digest_feedback(session, cfg, llm=llm, apply=apply)
    finally:
        if llm is not None:
            llm.close()
    if not res.get("ok"):
        console.print(f"[yellow]{res.get('message')}[/yellow]")
        engine.dispose()
        return
    console.print(f"已从 {res['feedback_count']} 条反馈归纳（来源：{res['source']}）：")
    console.print_json(json.dumps(res["proposal"], ensure_ascii=False))
    if res.get("applied"):
        console.print("[green]已写入 config/feedback_rules.yaml 并标记为已归纳。[/green]")
    else:
        console.print("[yellow]尚未写入规则。确认无误后运行：uv run nsbot feedback digest --apply[/yellow]")
    engine.dispose()


# ---------------------------------------------------------------------------
# 运行 / 控制台 / 暂停
# ---------------------------------------------------------------------------

@app.command("run")
def cmd_run(
    config: str | None = CONFIG_OPT,
    ui: bool = typer.Option(True, "--ui/--no-ui", help="同时启动本地审核控制台（默认开启）"),
    port: int | None = typer.Option(None, help="控制台端口（默认配置里的 8765）"),
    no_browser: bool = typer.Option(False, "--no-browser", help="启动时不自动打开浏览器"),
):
    """常驻运行：监测新帖子 → 生成草稿 → 控制台审核 → 按限额发布。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .pipeline.runner import Runner

    runner = Runner(cfg, factory)
    try:
        if ui:
            import uvicorn

            from .server.app import create_app

            # 先校验控制台口令，避免配置错误时仍开始后台任务。
            app_fastapi = create_app(cfg, factory)
        runner.start_background()
        console.print("[green]Runner 已启动[/green]（默认 review 模式：不点确认不会发布）")
        if ui:
            p = port or cfg.ui.port
            console.print(f"审核控制台：http://{cfg.ui.host}:{p}")
            try:
                import webbrowser

                # 延迟一点再开浏览器，避免抢在服务起来之前
                import threading

                if not no_browser and cfg.ui.host in ("localhost", "127.0.0.1"):
                    threading.Timer(1.2, lambda: webbrowser.open(f"http://{cfg.ui.host}:{p}")).start()
            except Exception:  # noqa: BLE001
                pass
            uvicorn.run(app_fastapi, host=cfg.ui.host, port=p, log_level="warning")
        else:
            try:
                while True:
                    import time

                    time.sleep(1)
            except KeyboardInterrupt:
                pass
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop()
        engine.dispose()
        console.print("已停止。")


@app.command("ui")
def cmd_ui(config: str | None = CONFIG_OPT, port: int | None = typer.Option(None, help="端口")):
    """只启动本地审核控制台（不启动自动监测/生成/发布线程）。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    import uvicorn

    from .server.app import create_app

    p = port or cfg.ui.port
    console.print(f"审核控制台：http://{cfg.ui.host}:{p}")
    try:
        uvicorn.run(create_app(cfg, factory), host=cfg.ui.host, port=p, log_level="warning")
    finally:
        engine.dispose()


@app.command("pause")
def cmd_pause(config: str | None = CONFIG_OPT, reason: str = typer.Option("命令行暂停", help="原因")):
    """暂停监测与生成（写入 data/STOP）：已确认的回复仍会继续发布。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .db import session_scope
    from .repo import set_paused

    with session_scope(factory) as session:
        set_paused(cfg, session, True, reason)
    console.print(f"[yellow]已暂停监测与生成[/yellow]（data/STOP 已写入，发布队列不受影响）。恢复：uv run nsbot resume")
    engine.dispose()


@app.command("resume")
def cmd_resume(config: str | None = CONFIG_OPT):
    """恢复监测与生成（清除暂停标志与 data/STOP）。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .db import session_scope
    from .repo import set_paused

    with session_scope(factory) as session:
        set_paused(cfg, session, False)
    console.print("[green]已恢复[/green]")
    engine.dispose()


@app.command("cleanup")
def cmd_cleanup(
    config: str | None = CONFIG_OPT,
    days: int | None = typer.Option(None, "--days", min=1, max=3650, help="覆盖保留天数（默认使用配置）"),
):
    """立即清理超过保留天数的已处理草稿、反馈、审计日志与帖子快照。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from .db import session_scope
    from .repo import cleanup_database

    with session_scope(factory) as session:
        res = cleanup_database(session, cfg, days=days)
    console.print("[green]清理完成[/green]")
    console.print_json(json.dumps(res, ensure_ascii=False))
    engine.dispose()


@app.command("stats")
def cmd_stats(config: str | None = CONFIG_OPT):
    """查看今日统计与队列状态。"""
    cfg = _cfg(config)
    engine, factory = _db(cfg)
    from sqlalchemy import func, select

    from .pipeline.publish import queue_summary
    from .db import session_scope
    from .models import Draft, Feedback, Post, PublishedReply, StyleSample
    from .repo import get_daily, today_str

    with session_scope(factory) as session:
        today = today_str(cfg)
        daily = get_daily(session, today, create=True)
        q = queue_summary(session, cfg)
        by_status = dict(session.execute(select(Post.status, func.count(Post.id)).group_by(Post.status)).all())
        pending = session.execute(select(func.count(Draft.id)).where(Draft.status == "pending_review")).scalar_one()
        published_total = session.execute(select(func.count(PublishedReply.id))).scalar_one()
        rejected_total = session.execute(select(func.count(Feedback.id)).where(Feedback.decision == "rejected")).scalar_one()
        own = session.execute(select(func.count(StyleSample.id)).where(StyleSample.source == "own")).scalar_one()
        comm = session.execute(select(func.count(StyleSample.id)).where(StyleSample.source == "community")).scalar_one()
        data = {
            "today": {
                "date": daily.date,
                "drafted": daily.drafted,
                "approved": daily.approved,
                "rejected": daily.rejected,
                "skipped": daily.skipped,
                "published": daily.published,
                "failed": daily.failed,
            },
            "queue": q,
            "posts_by_status": by_status,
            "pending_review": pending,
            "published_total": published_total,
            "rejected_total": rejected_total,
            "style_samples": {"own": own, "community": comm},
        }
    console.print_json(json.dumps(data, ensure_ascii=False, default=str))
    engine.dispose()


if __name__ == "__main__":
    app()
