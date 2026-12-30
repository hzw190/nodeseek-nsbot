(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const safeUrl = value => /^https?:\/\//i.test(value) ? esc(value) : "";
  const paths = {
    logout: "M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5M9 12h12m-5-5 5 5-5 5",
    plus: "M5 12h14M12 5v14",
    filter: "M3 5h18l-7 8v6l-4 2v-8z",
    tag: "M3 4h9l9 9-8 8-10-10zM8 8h.1",
    sliders: "M4 6h7m4 0h5M4 17h3m4 0h9M15 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0M11 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
    bolt: "M13 2 4 14h7l-1 8 10-12h-8z",
    save: "M4 3h13l4 4v13a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM8 3v6h8V3M7 21v-7h10v7",
    key: "M10 15a6 6 0 1 0-1-7 6 6 0 0 0 0 4L3 18v3h4v-2h3l2-3M16 8h.1",
    cpu: "M5 5h14v14H5ZM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3M9 9h6v6H9z",
    grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    inbox: "M3 13l3-9h12l3 9v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1zM3 13h5l2 3h4l2-3h5",
    layers: "m12 3 10 5-10 5L2 8zm-10 9 10 5 10-5M2 16l10 5 10-5",
    send: "M21.5 2.5 15 21.3l-4-8.2-8.3-4zM11 13 21.5 2.5",
    message: "M21 14a4 4 0 0 1-4 4H9l-6 3V8a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4zM8 9h8m-8 4h5",
    chat: "M21 11.5a9 8.5 0 0 1-12 8L3 21l1.5-5A9 8.5 0 1 1 21 11.5Z",
    activity: "M2 12h5l3-9 4 18 3-9h5",
    pause: "M8 5v14m8-14v14",
    play: "M6 4v16l14-8z",
    refresh: "M20 5v5h-5M4 19v-5h5M4.4 9a8 8 0 0 1 13.5-2.6L20 10M4 14l2.1 3.6a8 8 0 0 0 13.5-2.6",
    pen: "M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6M17 4a2.12 2.12 0 0 1 3 3l-8 8-4 1 1-4z",
    clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 6v6l4 2",
    chart: "M5 19V9m7 10V4m7 15v-6",
    sort: "M3 6h11M3 11h8M3 16h5M18 5v15m-4-4 4 4 4-4",
    search: "M17.5 10.5a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM16 16l5 5",
    down: "m6 9 6 6 6-6", up: "m18 15-6-6-6 6", left: "m15 6-6 6 6 6", right: "m9 6 6 6-6 6",
    link: "M10 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5M14 3h7v7M21 3 10 14",
    spark: "M10 5c1.1 6 2.2 7.2 8 8-5.8.9-7 2-8 8-1-6-2.2-7.1-8-8 5.8-.8 7-2 8-8ZM19 2v6m-3-3h6",
    shield: "M12 2 4 5v6q0 7 8 11 8-4 8-11V5zM8.5 12l2.5 2.5 5-5",
    replace: "M7 7h14l-4-4m0 14H3l4 4M3 17l4-4M21 7l-4 4",
    enter: "M20 5v8a2 2 0 0 1-2 2H4m5-5-5 5 5 5",
    undo: "M3 6v6h6m-6 0 3-3a9 9 0 0 1 15 7",
    skip: "m4 5 11 7-11 7zM19 5v14",
    trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5",
    dislike: "M17 14V4h-11q-2 0-2.5 2L2 12q-.5 3 2.5 3H10l-1 5a2 2 0 0 0 3 1l5-7h3a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2h-3",
    x: "M6 6l12 12M6 18 18 6", check: "m4 12 5 5L20 6",
    photo: "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 18l5-5 3 3 5-6 5 6M9 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0",
    user: "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M5 21v-2a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v2",
    info: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 11v5M12 8v.1",

  };
  const icon = name => `<svg class="icon i-${name}" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
  $$("[data-icon]").forEach(el => { el.outerHTML = icon(el.dataset.icon); });

  const state = {
    tab: "pending", stats: null, queue: { pending: [], queued: [] },
    selected: { pending: null, queued: null }, edits: new Map(), later: new Set(),
    busy: new Set(), visible: [], loading: false, retry: false, recent: [], recentTotal: null,
  };
  const pending = () => state.tab === "pending";
  const inInbox = () => pending() || state.tab === "queued";
  const selectedId = () => state.selected[state.tab];
  const selected = () => state.visible.find(d => d.id === selectedId());
  const draftText = d => state.edits.get(d.id) ?? d.final_text ?? "";
  const pad = n => String(n).padStart(2, "0");
  const parseTime = iso => {
    if (!iso) return new Date(NaN);
    const s = String(iso);
    return new Date(/(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(s) ? s : `${s}Z`);
  };
  const time = iso => {
    if (!iso) return "—";
    const date = parseTime(iso);
    return `${pad(date.getMonth()+1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  };
  function ago(iso) {
    const min = Math.floor((Date.now() - parseTime(iso)) / 60000);
    if (!iso || !Number.isFinite(min)) return "";
    if (min < 1) return "刚刚";
    if (min < 60) return `${min} 分钟前`;
    if (min < 1440) return `${Math.floor(min/60)} 小时前`;
    return `${Math.floor(min/1440)} 天前`;
  }
  const score = n => n == null ? "—" : Number(n).toFixed(2);

  const names = { agree: "附和", quip: "调侃", add_point: "补充", experience: "分享经验", joke: "接梗",
    ask: "提问", warn: "提醒", short: "短句", ultra: "超短句", two_clause: "两个短分句",
    approved: "已确认", queued: "等待发布", publishing: "发布中", watching: "观察中", replied: "已回复",
    skipped: "已跳过", drafted: "已生成", eligible: "可生成", failed: "失败", own: "个人", community: "社区" };
  const label = key => esc(Object.hasOwn(names, key) ? names[key] : key);
  function toast(msg) {
    $("#toast").textContent = msg;
    $("#toast").classList.add("show");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => $("#toast").classList.remove("show"), 2700);
  }

  function leaveConsole() {
    if (state.leaving) return;
    state.leaving = true;
    document.body.hidden = true;
    location.replace("./login" + location.hash);
  }
  const sessionChannel = "BroadcastChannel" in window ? new BroadcastChannel("nsbot-console") : null;
  sessionChannel?.addEventListener("message", ev => { if (ev.data === "logout") leaveConsole(); });
  window.addEventListener("pageshow", ev => { if (ev.persisted) location.reload(); });

  async function api(path, body) {
    const options = body === undefined ? {} : {
      method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json" },
    };
    const url = "./api/" + path;
    let r = await fetch(url, options);
    // 仅重试网关临时失败的读取请求。审核、发送与保存操作不能自动重放。
    if (body === undefined && [502, 503, 504, 522, 524].includes(r.status)) {
      await new Promise(resolve => setTimeout(resolve, 350));
      r = await fetch(url);
    }
    if (r.status === 401) {
      leaveConsole();
      throw new Error("登录已过期");
    }
    if (!r.ok) {
      const data = await r.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${r.status}`);
    }
    return r.json();
  }

  // 发布不受时间限制，也不受「暂停运行」影响；review 模式下手动确认的草稿立即发布。
  function publishState(q) {
    if (q.can_publish) return "可发布";
    const reason = q.can_publish_reason || "";
    if (q.circuit?.open) return "已熔断";
    if (reason.startsWith("daily_limit")) return "已达每日发布上限";
    if (reason.startsWith("hourly_limit")) return "已达每小时发布上限";
    if (reason.startsWith("burst_limit")) return "已达短时发送上限，队列截流中";
    if (reason.startsWith("min_interval")) return `等待发布间隔（约 ${Math.ceil(parseInt(reason.match(/\d+/)?.[0] || 0) / 60)} 分钟）`;
    return reason || "暂不可发布";
  }
  function renderHeader() {
    const st = state.stats, q = st.queue, t = st.today, lg = st.login || {};
    const warn = st.paused || st.circuit?.open;
    const run = $("#run-state");
    run.textContent = st.paused ? "已暂停" : st.circuit?.open ? "已熔断" : "运行中";
    run.title = st.paused
      ? `${st.pause_reason || "监测与生成已暂停"}（发布队列继续运行）`
      : run.textContent;
    run.className = "run-state " + (warn ? "warn" : "ok");
    const pause = $("#btn-pause");
    pause.innerHTML = st.paused ? icon("play") + "恢复运行" : icon("pause") + "暂停运行";
    pause.title = st.paused ? "恢复监测与生成（发布队列不受影响）" : "暂停监测与生成，已确认的回复继续发布";
    pause.disabled = state.busy.has("pause");
    const user = lg.name || "已登录";
    $("#account").innerHTML = lg.logged_in
      ? `<span class="userpic">${esc(Array.from(user)[0].toUpperCase())}</span>`
      : `<span class="userpic guest">${icon("user")}</span>`;
    $("#account").title = lg.logged_in ? `已登录 · ${user}` : (lg.detail || "未确认登录");
    $("#account-name").textContent = lg.logged_in ? user : "未确认登录";
    const queueState = publishState(q);
    $("#account-note").textContent = st.paused ? `监测与生成已暂停 · ${queueState}` : queueState;
    $("#btn-reset-circuit").hidden = !st.circuit?.open;
    const count = q.queued + q.publishing;
    $("#cnt-queued").hidden = !count;
    $("#cnt-queued").textContent = count;
    $("#mode").textContent = st.mode === "auto" ? "全自动模式" : "逐条审核模式";
    $("#sync").textContent = `上次更新 ${new Date().toLocaleTimeString("zh-CN", {hour12: false})} · 每 5 秒刷新`;
    $("#btn-refresh").title = `刷新数据（${$("#sync").textContent}）`;

    const notices = [];
    if (st.mode === "auto") notices.push("全自动模式已开启，回复无需逐条确认");
    if (st.circuit?.open) notices.push(`已熔断至 ${time(st.circuit.open_until)}，${st.circuit.reason}`);
    if (!lg.logged_in) {
      const networkIssue = /timed out|timeout|网络请求失败|连接超时|connection reset/i.test(lg.detail || "");
      notices.push(networkIssue ? "服务器暂时无法连接 NodeSeek，论坛登录状态尚未确认" :
        `尚未确认论坛登录，${lg.detail || "请检查登录状态"}`);
    }
    if (!st.circuit?.open && !q.can_publish) notices.push(publishState(q));
    $("#notice").hidden = !notices.length;
    $("#notice").textContent = notices.join(" · ");

    $("#today-sent").textContent = t.queue_published ?? q.today_published ?? 0;
    $(".today-count").title = `今日已发 ${$("#today-sent").textContent} 条，上限 ${q.daily_limit} 条`;
  }

  // 本地生成论坛用户名的小头像，无需对外请求。
  function avatar(author) {
    const seed = Array.from(author || "?").reduce((a, b) => (a * 31 + b.codePointAt(0)) >>> 0, 0);
    const palette = [["#ffe0b7","#ffaf68"],["#d3ebff","#83bcff"],["#dbd5ff","#ae9cf6"],
      ["#c7f4de","#65d8b6"],["#ffd9e7","#fc91b2"],["#cff2fa","#74d3ea"]];
    const [bg, fg] = palette[seed % palette.length];
    const smiles = ["M13 20q3 4 6 0", "M14 21h4", "M13 19a3 3 0 0 0 6 0Z"];
    return `<svg class="avatar" viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" fill="${bg}"/><circle cx="${seed % 15 + 9}" cy="21" r="15" fill="${fg}"/>
      <g stroke="#263654" stroke-width="1.8" stroke-linecap="round" fill="none" transform="rotate(${seed%31-15} 16 16)">
        <path d="M11 14v2m10-2v2" stroke-width="2.3"/><path d="${smiles[(seed >>> 3) % 3]}"/>
      </g></svg>`;
  }
  const category = d => `<span class="category" data-category="${esc(d.category)}">${esc(d.category || "未分类")}</span>`;
  const title = d => esc(d.post_title || `帖子 #${d.post_id}`);
  const postLink = (d, text) => `<a href="${safeUrl(d.post_url)}" target="_blank" rel="noopener noreferrer">${text}${icon("link")}</a>`;
  const empty = (symbol, heading, detail = "") => `<div class="empty">
    <div class="illustration">${icon(symbol)}</div><h2>${esc(heading)}</h2>${detail ? `<p>${esc(detail)}</p>` : ""}</div>`;
  function renderIdle() {
    const st = state.stats, cfg = st.config, t = st.today;
    const titleText = pending() ? "暂无待审核草稿" : "暂无排队中的回复";
    const description = pending()
      ? st.mode === "auto" ? "全自动模式下，新草稿直接进入发布队列" :
        `新帖达到 ${cfg.trigger_min_comments} 条评论和第 ${cfg.trigger_min_pages} 页后，系统会为符合条件的帖子生成草稿。`
      : "审核通过的回复会进入发布队列，发布后可在「已发送」查看。";
    let info;
    if (pending()) {
      const base = st.paused ? "已暂停运行" : "观察中 " + (st.posts_by_status.watching || 0) + " 帖";
      const eligible = st.posts_by_status.eligible || 0;
      const capReached = t.drafted >= t.draft_limit;
      const draftInfo = capReached
        ? `今日草稿 ${t.drafted}/${t.draft_limit} 条（已达每日草稿上限${eligible ? `，${eligible} 帖待生成` : ""}，次日 0 点恢复，可在设置中调大）`
        : `今日草稿 ${t.drafted}/${t.draft_limit} 条 · 今日通过 ${t.approved} 条`;
      info = `${base} · ${draftInfo}`;
    } else {
      info = `${esc(publishState(st.queue))} · 今日已发 ${st.queue.today_published} 条`;
    }
    $("#idle-info").innerHTML = `<h1>${titleText}</h1><p>${description}</p>
      <div class="queue-state">${icon("activity")}${info}</div>`;
    $("#recent").hidden = !state.recent.length;
    $("#recent-list").innerHTML = state.recent.map(item =>
      `<article><div>${postLink(item, title(item))}<p>${esc(item.content)}</p></div>
       <time>${time(item.published_at)}</time></article>`).join("");
  }
  const noMatch = () => empty("search", "没有匹配的草稿", "试试其他关键词，或清空搜索");
  function draftRow(d) {
    const isEdited = state.edits.has(d.id);
    const status = pending() ? (d.stale ? "已超时" : isEdited ? "已编辑" : "") : label(d.status);
    const stamp = pending() ? d.created_at : (d.reviewed_at || d.created_at);
    return `<button class="draft" data-id="${esc(d.id)}" aria-current="${d.id === selectedId()}">
      <span class="draft-title">${title(d)}</span>
      <span class="draft-meta">${category(d)}<span class="author">${esc(d.author || "匿名")}</span>
        <span class="comment-num">${icon("chat")}${esc(d.comment_count ?? d.comment_count_at_draft ?? 0)}</span>
        <span class="stamp ${pending() && d.stale ? "overdue" : ""}" title="${time(stamp)}">${status || ago(stamp)}</span>
      </span></button>`;
  }
  function renderList() {
    const tab = state.tab, term = $("#search").value.trim().toLowerCase();
    const staleCount = state.queue.stale_count || 0;
    const staleMins = state.queue.stale_after_minutes ?? 120;
    const cleanupBtn = $("#cleanup-stale");
    cleanupBtn.hidden = !pending() || staleCount <= 0;
    cleanupBtn.title = `清理超过 ${staleMins} 分钟未处理的待审核草稿（共 ${staleCount} 条），标记为已跳过`;
    cleanupBtn.setAttribute("aria-label", `清理超时草稿 ${staleCount} 条`);
    $("#cleanup-stale-count").textContent = staleCount;
    const list = state.queue[tab].filter(d => !state.later.has(d.id) && (!term ||
      [d.post_title, d.author, d.category, d.final_text, draftText(d)].some(v => v?.toLowerCase().includes(term))));
    const sort = $("#sort").value;
    if (sort === "latest") list.reverse();
    if (sort === "score") list.sort((a, b) => b.total_score - a.total_score);
    const prev = state.visible.findIndex(d => d.id === selectedId());
    state.visible = list;
    if (!selected()) state.selected[tab] = list[Math.max(0, Math.min(prev, list.length-1))]?.id ?? null;
    const idle = !list.length && !term && (!pending() || !state.later.size);
    $("#idle").hidden = !idle;
    $("#inbox").hidden = idle;
    if (!list.length) document.body.classList.remove("reading");
    if (idle) {
      $("#draft-list").replaceChildren();
      state.lastList = null;
      $("#detail").replaceChildren();
      delete $("#detail").dataset.key;
      renderIdle();
      return;
    }
    const st = state.stats;
    $("#monitor").innerHTML = pending()
      ? `${icon("activity")}${st.paused ? "已暂停运行" : "观察中 " + (st.posts_by_status.watching || 0) + " 帖"}<span>${st.mode === "auto" ? "全自动" : "逐条审核"}</span>`
      : `${icon("clock")}${esc(publishState(st.queue))}<span>发布中 ${st.queue.publishing} 条</span>`;
    $("#list-title").textContent = pending() ? "待审核" : "发布队列";
    $("#cnt-pending").textContent = list.length;
    $("#restore").hidden = !pending() || !state.later.size;
    $("#restore").textContent = `稍后处理 ${state.later.size} 条 · 恢复显示`;
    const el = $("#draft-list");
    const html = list.length ? list.map(draftRow).join("") : term ? noMatch() : "";
    if (html !== state.lastList) {
      const scroll = el.scrollTop, focused = document.activeElement.closest(".draft")?.dataset.id;
      el.innerHTML = html;
      state.lastList = html;
      el.scrollTop = scroll;
      if (focused) $$(".draft", el).find(b => b.dataset.id === focused)?.focus({preventScroll:true});
    }
    renderDetail();
  }

  function images(urls, caption) {
    return (urls || []).filter(safeUrl).map((url, i) =>
      `<button class="image-btn" data-img-url="${safeUrl(url)}" data-img-cap="${esc(caption)} · 图片 ${i+1}">${icon("photo")}图片 ${i+1}</button>`).join("");
  }
  function comments(d) {
    const rows = d.comments || [];
    if (!rows.length) return "";
    const people = [...new Set(rows.map(c => c.author))].slice(0, 3);
    const caption = d.comment_count > rows.length
      ? `查看回复（已加载 ${rows.length} / ${d.comment_count}）` : `查看 ${rows.length} 条回复`;
    return `<details class="comments">
      <summary><span class="faces">${people.map(avatar).join("")}</span>${caption}${icon("down")}</summary>
      <ol>${rows.map(c => `<li>${avatar(c.author)}<div><b>${esc(c.author)}</b><span class="floor">#${esc(c.floor)}</span>
        <div class="comment-text">${esc(c.text)} ${images(c.images, "#"+c.floor+" "+c.author)}</div></div></li>`).join("")}</ol>
    </details>`;
  }
  function post(d) {
    return `<div class="meta">${avatar(d.author)}<strong>${esc(d.author || "匿名")}</strong>${category(d)}
      <span class="post-facts">
        <span class="post-time">${time(d.post_created_at)}</span>
        <span class="post-count">${icon("chat")}${esc(d.comment_count ?? d.comment_count_at_draft ?? 0)} 条评论${d.page_count ? " · 共 "+esc(d.page_count)+" 页" : ""}</span>
      </span>
      ${postLink(d, "查看原帖")}</div>
      <h2>${title(d)}</h2>
      ${d.post_excerpt ? `<div class="excerpt">${esc(d.post_excerpt)}</div>` : ""}
      ${images(d.post_images, "原帖")}${comments(d)}`;
  }

  function scores(d) {
    const sd = d.score_detail || {};
    const level = d.ai_score == null ? "" : d.ai_score >= .45 ? "high" : d.ai_score >= .28 ? "medium" : "low";
    return `<details class="scores">
      <summary><span class="ai ${level}">${icon("shield")}AI 味 ${score(d.ai_score)}</span>
        <span>综合分 ${score(d.total_score)}</span>${icon("down")}</summary>
      <div class="score-details">
        <b>原稿评分</b>
        <span>风格　${label(d.archetype || "—")}</span><span>篇幅　${label(sd.bucket || "—")}</span>
        <span>篇幅匹配　${score(sd.style_fit)}</span><span>内容贴合　${score(sd.relevance)}</span>
        ${d.reason && !d.reason.startsWith("原型 ") ? `<span>${esc(d.reason)}</span>` : ""}
      </div></details>`;
  }
  function composer(d) {
    const alternatives = (d.candidates || []).filter(c => c.text && c.text !== d.primary_text && c.text !== d.final_text);
    return `<div class="row composer-head"><h3>${icon("spark")}${pending() ? "回复草稿" : "已确认回复"}</h3>${scores(d)}</div>
      ${pending() ? `<div class="editor">
          <textarea class="reply-text" rows="2" aria-label="回复内容" placeholder="输入回复内容…" spellcheck="false">${esc(draftText(d))}</textarea>
          <div class="edit-meta">
            <span class="style-note">${[d.archetype, d.score_detail?.bucket].filter(Boolean).map(label).join(" · ")}</span>
            <button class="soft-link" id="undo" hidden>${icon("undo")}还原草稿</button>
            <span id="length"></span>
          </div>
        </div>
        ${alternatives.length ? `<div class="cands"><div class="cand-label">备选回复</div>
          ${alternatives.map(c => `<button class="cand" data-cand="${esc(c.text)}" title="填入回复框">
            <span>${esc(c.text)}${c.source === "quick" ? ` <small>词库</small>` : ""}</span>${icon("enter")}</button>`).join("")}</div>` : ""}`
        : `<div class="queued-text">${esc(d.final_text)}</div>`}
      ${d.error ? `<p class="overdue">${esc(d.error)}</p>` : ""}`;
  }
  function actions(d) {
    if (!pending()) return `<span class="queue-state">${icon("clock")}${label(d.status)} · ${esc(publishState(state.stats.queue))}</span>`;
    return `<button class="btn plain" data-action="snooze" title="暂时隐藏，可在列表中恢复">${icon("clock")}稍后</button>
      <button class="btn plain" data-action="skip">${icon("skip")}跳过本帖</button>
      <button class="btn" data-action="reject">${icon("dislike")}不发</button>
      <button class="btn primary" data-action="approve">${icon("send")}确认发送</button>`;
  }

  function updateEditor(d) {
    const ta = $(".reply-text");
    const changed = ta.value !== d.final_text;
    $("#length").textContent = `${Array.from(ta.value).length} 字`;
    $("#undo").hidden = !changed;
    $(".style-note").hidden = changed;
    $(".scores").hidden = changed;
    $("[data-action=approve]").disabled = !ta.value.trim() || state.busy.has(d.id);
    const stamp = $('.draft[aria-current="true"] .stamp');
    if (stamp && !d.stale) stamp.textContent = changed ? "已编辑" : ago(d.created_at);
  }
  function renderDetail() {
    const el = $("#detail"), d = selected();
    if (!d) {
      el.innerHTML = $("#search").value.trim() ? noMatch() :
        empty("clock", "剩余草稿已设为稍后处理", "点击列表中的「恢复显示」即可继续审核");
      delete el.dataset.key;
      return;
    }
    // 轮询时只更新变化的区域，避免重建编辑框或打断中文输入。
    const key = JSON.stringify([state.tab, d.id, d.status, d.updated_at]);
    const change = el.dataset.key !== key;
    if (change) {
      el.dataset.key = key;
      el.innerHTML = `<div class="detail-nav">
        <button class="back" id="back">${icon("left")}返回列表</button>
        <span id="position"></span>
        <button class="icon-btn" id="prev" aria-label="上一条">${icon("left")}</button>
        <button class="icon-btn" id="next" aria-label="下一条">${icon("right")}</button>
        </div>
        <article class="post"></article>
        <section class="composer">${composer(d)}</section>
        <div class="actions">${actions(d)}</div>`;
    }
    const index = state.visible.indexOf(d);
    $("#prev").disabled = index <= 0;
    $("#next").disabled = index >= state.visible.length - 1;
    $("#position").textContent = `${index + 1} / ${state.visible.length}`;
    const postEl = $(".post");
    const signature = JSON.stringify([d.comment_count, d.page_count, d.comments, d.post_excerpt, d.post_images]);
    if (change || state.postSignature !== signature) {
      const opened = $(".comments")?.open, offset = $(".comments ol")?.scrollTop;
      postEl.innerHTML = post(d);
      state.postSignature = signature;
      if (opened && $(".comments")) {
        $(".comments").open = true;
        $(".comments ol").scrollTop = offset;
      }
    }
    if (!pending()) {
      $(".actions").innerHTML = actions(d);
      return;
    }
    let warning = $(".stale");
    if (d.stale && !warning) {
      $(".composer").insertAdjacentHTML("afterbegin", '<div class="stale notice"></div>');
      warning = $(".stale");
    }
    if (d.stale) warning.textContent = `草稿已超时，生成于 ${ago(d.created_at)}。发送前请核对原帖。`;
    else warning?.remove();
    $$(".actions button, .cand, #undo, .reply-text").forEach(b => b.disabled = state.busy.has(d.id));
    updateEditor(d);
  }

  function renderHistory(items) {
    const rows = items.map(item => `<article class="record">
        <div class="row">${postLink(item, title(item))}<time>${time(item.published_at)}</time></div>
        <p>${esc(item.content)}</p>
        <div class="record-meta"><span class="${item.verified ? "low" : "medium"}">${item.verified ? "已验证可见" : "等待验证"}</span>
        ${item.floor ? "第 "+esc(item.floor)+" 楼 · " : ""}${esc(item.method)}</div>
      </article>`);
    const blank = empty("send", "暂无发送记录", "成功发布的回帖会显示在这里");
    $("#tab-published").innerHTML = `<div class="panel history">
      <h1>已发送<small>最近 ${items.length} 条</small></h1>${rows.join("") || blank}</div>`;
  }

  async function refresh(manual = false) {
    if (state.loading) { state.retry = true; return; }
    state.loading = true;
    if (manual) $("#btn-refresh").classList.add("spinning");
    try {
      const [stats, queue] = await Promise.all([api("stats"), inInbox() ? api("queue") : null]);
      // 切换页面或提交操作后会再取一次，避免用较早的快照恢复已处理的草稿。
      if (state.retry) return;
      state.stats = stats;
      if (queue) {
        state.queue = queue;
        const ids = new Set(queue.pending.map(d => d.id));
        for (const id of state.edits.keys()) if (!ids.has(id)) state.edits.delete(id);
        for (const id of state.later) if (!ids.has(id)) state.later.delete(id);
      }
      renderHeader();
      if (inInbox()) {
        renderList();
        if (!$("#idle").hidden && state.recentTotal !== stats.published_total) {
          const recent = await api("published?limit=3");
          state.recent = recent.items;
          state.recentTotal = stats.published_total;
          if (!$("#idle").hidden) renderIdle();
        }
      } else if (state.tab === "published") {
        const data = await api("published");
        if (state.tab === "published") renderHistory(data.items);
      }
      $("#error").hidden = true;
      if (manual) toast("数据已刷新");
    } catch (err) {
      $("#error").textContent = "数据刷新失败，正在等待重试 · " + err.message;
      $("#error").hidden = false;
      if (!state.stats) $("#run-state").textContent = "连接失败";
    } finally {
      state.loading = false;
      setTimeout(() => $("#btn-refresh").classList.remove("spinning"), 450);
      if (state.retry) { state.retry = false; refresh(); }
    }
  }

  function changeTab(tab) {
    if (!$$("#tabs button").some(b => b.dataset.tab === tab)) return;
    if (tab === state.tab && !document.body.classList.contains("reading")) return;
    if (tab !== "settings" && location.hash.startsWith("#settings/")) {
      history.replaceState(null, "", location.pathname + location.search);
    }
    state.tab = tab;
    $("#idle").hidden = true;
    document.body.classList.remove("reading");
    $$("#tabs button").forEach(b => b.dataset.tab === tab ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
    $("#inbox").hidden = !inInbox();
    for (const name of ["published", "settings"]) $("#tab-" + name).hidden = tab !== name;
    $("#search").value = "";
    state.visible = [];
    if (state.stats && inInbox()) renderList();
    else if (tab === "settings") window.nsbotSettings?.open();
    else if (!inInbox() && !$("#tab-" + tab).hasChildNodes()) $("#tab-" + tab).innerHTML = '<div class="panel empty">正在加载…</div>';
    window.scrollTo(0, 0);
    refresh();
  }
  function choose(id) {
    const prev = $('.draft[aria-current="true"]');
    prev?.setAttribute("aria-current", "false");
    state.selected[state.tab] = id;
    const row = $$(".draft").find(b => b.dataset.id === id);
    row?.setAttribute("aria-current", "true");
    if (prev !== row) state.lastList = null;
    renderDetail();
    if (matchMedia("(max-width: 760px)").matches) {
      document.body.classList.add("reading");
      window.scrollTo(0, 0);
    } else {
      if ($("#inbox").getBoundingClientRect().top < $(".topbar").offsetHeight) $("#inbox").scrollIntoView();
      row?.scrollIntoView({block: "nearest"});
    }
  }
  function edit(value) {
    const d = selected();
    if (!pending() || !d) return;
    if (value === d.final_text) state.edits.delete(d.id);
    else state.edits.set(d.id, value);
    updateEditor(d);
  }
  function preview(button) {
    const dialog = $("#img-modal"), img = $("#img-modal-img"), caption = $("#img-modal-cap");
    dialog.dataset.pending = "";
    caption.textContent = "正在加载图片…";
    img.onload = () => {
      caption.textContent = button.dataset.imgCap;
      delete dialog.dataset.pending;
    };
    img.onerror = () => { caption.textContent = "图片加载失败，链接可能已失效或限制了访问"; };
    img.src = button.dataset.imgUrl;
    dialog.showModal();
  }

  const rejectDialog = $("#reject");
  function showReject(id) {
    const reasons = ["太AI", "太水", "不合适", "重复", "不感兴趣", "太长", "太敷衍", "其他"];
    rejectDialog.dataset.id = id;
    $("#reject-error").textContent = "";
    $(".suggest").value = "";
    $("#tags").innerHTML = reasons.map(tag => `<button aria-pressed="false" data-tag="${tag}">${tag}</button>`).join("");
    rejectDialog.showModal();
  }
  async function review(id, action) {
    const d = state.queue.pending.find(item => item.id === id);
    if (!d) { rejectDialog.close(); toast("该草稿已不在待审核列表中"); return; }
    if (state.busy.has(id)) return;
    let body = {};
    if (action === "approve") {
      const text = $(".reply-text").value.trim();
      if (!text) return toast("回复不能为空");
      body = { text };
    }
    if (action === "reject") {
      body = { reason_tag: $('#tags [aria-pressed="true"]')?.dataset.tag || "", suggestion: $(".suggest").value.trim() };
      $("#reject-confirm").disabled = true;
    }
    state.busy.add(id);
    renderDetail();
    try {
      await api(`drafts/${encodeURIComponent(id)}/${action}`, body);
      if (action === "reject") rejectDialog.close();
      if (action === "snooze") state.later.add(id);
      else {
        state.edits.delete(id);
        state.queue.pending = state.queue.pending.filter(item => item.id !== id);
      }
      toast({ approve: "已确认，加入发布队列", reject: "已记录反馈", skip: "已跳过本帖", snooze: "已移至稍后处理" }[action]);
      if (inInbox()) renderList();
      if (selectedId() !== id && pending()) {
        if (document.body.classList.contains("reading")) window.scrollTo(0, 0);
        else $('.draft[aria-current="true"]')?.scrollIntoView({block: "nearest"});
      }
      refresh();
    } catch (err) {
      if (rejectDialog.open) $("#reject-error").textContent = err.message;
      else toast("操作失败 · " + err.message);
    } finally {
      state.busy.delete(id);
      $("#reject-confirm").disabled = false;
      if (inInbox()) renderDetail();
    }
  }

  async function cleanupStale() {
    const count = state.queue.stale_count || 0;
    if (!count || state.busy.has("cleanup-stale")) return;
    const mins = state.queue.stale_after_minutes ?? 120;
    if (!confirm(`确认将 ${count} 条超过 ${mins} 分钟未处理的待审核草稿标记为已跳过吗？`)) return;
    const button = $("#cleanup-stale");
    state.busy.add("cleanup-stale");
    button.disabled = true;
    try {
      const res = await api("drafts/cleanup-stale", {});
      toast(`已清理 ${res.cleaned ?? 0} 条超时草稿`);
      await refresh();
    } catch (err) {
      toast("清理失败 · " + err.message);
    } finally {
      state.busy.delete("cleanup-stale");
      button.disabled = false;
    }
  }

  async function toggleSystem(button) {
    if (!state.stats) return;
    const pause = button.id === "btn-pause";
    const next = !state.stats.paused;
    if (pause && next && !confirm("暂停后只停止监测与生成，已确认的回复仍会继续发布。确认暂停吗？")) return;
    if (!pause && !confirm("请先确认已排除风控或登录问题。继续解除熔断吗？")) return;
    const key = pause ? "pause" : "reset-circuit";
    if (state.busy.has(key)) return;
    state.busy.add(key);
    button.disabled = true;
    try {
      await api(key, pause ? { paused: next, reason: next ? "控制台手动暂停" : "" } : {});
      toast(pause ? (next ? "已暂停监测与生成" : "已恢复运行") : "熔断已解除");
      await refresh();
    } catch (err) { toast("操作失败 · " + err.message); }
    finally { state.busy.delete(key); button.disabled = false; }
  }

  document.addEventListener("click", async ev => {
    const b = ev.target.closest("button");
    if (!ev.target.closest("#account-menu summary")) $("#account-menu").open = false;
    if (ev.target === $("#img-modal")) $("#img-modal").close();
    if (!ev.target.closest(".scores")) $(".scores[open]")?.removeAttribute("open");
    if (!b) return;
    if (b.hasAttribute("data-close")) return b.closest("dialog").close();
    if (b.dataset.tab) return changeTab(b.dataset.tab);
    if (b.dataset.imgUrl) return preview(b);
    if (b.id === "btn-refresh") return refresh(true);
    if (b.id === "btn-logout") {
      if ((state.edits.size || $("#save-state")?.textContent) && !confirm("退出后将丢失未保存的修改。确认退出吗？")) return;
      try {
        await api("logout", {});
        sessionChannel?.postMessage("logout");
        leaveConsole();
      } catch (err) { toast("退出失败 · " + err.message); }
      return;
    }
    if (b.id === "btn-pause" || b.id === "btn-reset-circuit") return toggleSystem(b);
    if (b.dataset.id) return choose(b.dataset.id);
    if (b.id === "back") {
      document.body.classList.remove("reading");
      return $('.draft[aria-current="true"]')?.scrollIntoView({block:"nearest"});
    }
    if (b.id === "prev" || b.id === "next") {
      const index = state.visible.indexOf(selected()) + (b.id === "next" ? 1 : -1);
      return choose(state.visible[index].id);
    }
    if (b.id === "restore") { state.later.clear(); return renderList(); }
    if (b.id === "cleanup-stale") return cleanupStale();
    if (b.dataset.cand || b.id === "undo") {
      const ta = $(".reply-text");
      ta.value = b.dataset.cand ?? selected().final_text;
      edit(ta.value);
      return ta.focus();
    }
    if (b.dataset.tag) {
      const pressed = b.getAttribute("aria-pressed") === "true";
      $$("#tags button").forEach(tag => tag.setAttribute("aria-pressed", String(tag === b && !pressed)));
      return;
    }
    if (b.id === "reject-confirm") return review(rejectDialog.dataset.id, "reject");
    if (b.dataset.action === "reject") return showReject(selectedId());
    if (b.dataset.action) return review(selectedId(), b.dataset.action);
  });

  $("#img-modal").addEventListener("close", () => $("#img-modal-img").removeAttribute("src"));
  $("#detail").addEventListener("input", ev => { if (ev.target.matches(".reply-text")) edit(ev.target.value); });
  const filter = () => { if (state.stats) { renderList(); $("#draft-list").scrollTop = 0; } };
  $("#search").addEventListener("input", filter);
  $("#sort").addEventListener("change", filter);
  document.addEventListener("keydown", ev => {
    if (ev.key === "Escape") {
      $(".scores[open]")?.removeAttribute("open");
      if ($("#account-menu").open) {
        $("#account-menu").open = false;
        $("#account-menu summary").focus();
      }
    }
    if (!inInbox() || ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey ||
        $("dialog[open]") || ev.target.closest("input, textarea, select")) return;
    if (ev.key === "/" && $("#search").offsetWidth) {
      ev.preventDefault();
      $("#search").focus();
    }
    if (ev.target.matches(".draft") && ["ArrowUp", "ArrowDown"].includes(ev.key)) {
      ev.preventDefault();
      const row = ev.key === "ArrowUp" ? ev.target.previousElementSibling : ev.target.nextElementSibling;
      row?.focus();
      if (row && !matchMedia("(max-width: 760px)").matches) choose(row.dataset.id);
    }
  });
  setInterval(() => { if (!document.hidden && !state.loading) refresh(); }, 5000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  window.nsbotConsole = { state, api, toast, icon, esc, refresh, changeTab };
  refresh();
})();

