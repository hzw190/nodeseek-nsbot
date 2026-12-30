/* 本地设置。面板切换保留表单，保存时按原接口提交有变化的字段。 */
(() => {
  "use strict";
  const root = document.querySelector("#tab-settings");
  const $ = (s, el = root) => el.querySelector(s);
  const $$ = (s, el = root) => Array.from(el.querySelectorAll(s));
  const { api, esc, icon, toast, refresh } = window.nsbotConsole;
  const pages = [
    ["limits", "send", "发布与限额"],
    ["monitor", "activity", "帖子监测"],
    ["checkin", "clock", "自动签到"],
    ["retention", "trash", "数据清理"],
    ["boards", "grid", "板块筛选"],
    ["keywords", "tag", "关键词过滤"],
    ["generation", "spark", "生成与质检"],
    ["persona", "user", "人设与风格"],
    ["quick", "message", "短评词库"],
    ["models", "cpu", "API 与模型"],
  ];
  let settings, busy = false, current = "limits", baseline, bulkTarget, llm;
  const get = (obj, path) => path.split(".").reduce((item, key) => item?.[key], obj);
  const binding = (sec, path) => `data-s="${sec}" data-p="${esc(path)}"`;
  const section = (name, content, desc = "") => `<section class="setting-block">
    <h3>${name}</h3>${desc ? `<p class="help">${esc(desc)}</p>` : ""}${content}</section>`;
  const grid = (content, cols = 3) => `<div class="form-grid cols-${cols}">${content}</div>`;
  const field = (title, content, hint = "") => `<div class="setting-field">
    <span class="field-title">${esc(title)}</span>${content}${hint ? `<small>${esc(hint)}</small>` : ""}</div>`;
  const units = unit => unit ? `<span class="unit">${unit}</span>` : "";

  function number(path, title, unit, min, max, opts = {}) {
    const sec = opts.sec || "config";
    const scale = unit === "%" ? 100 : 1;
    const raw = get(settings[sec], path);
    const val = raw == null ? "" : Number((raw * scale).toFixed(8));
    return field(title, `<div class="setting-control"><input type="number" ${binding(sec,path)}
      aria-label="${title}" min="${min}" ${max == null ? "" : `max="${max}"`}
      step="${opts.step || (scale === 100 ? 'any' : 1)}" data-scale="${scale}" required value="${val}">${units(unit)}</div>`, opts.hint);
  }
  const ratio = (path,title,sec) => number(path,title,"%",0,100,{sec});
  function pair(path, title, unit, min = 0) {
    const vals = get(settings.config, path);
    const input = i => `<input type="number" ${binding("config",path)} aria-label="${title}${i ? "最大值" : "最小值"}"
      data-index="${i}" step="1" required min="${min}" value="${esc(vals[i])}">`;
    return field(title, `<div class="setting-control pair">${input(0)}<span>至</span>${input(1)}${units(unit)}</div>`);
  }
  function toggle(sec, path, title, desc) {
    const on = get(settings[sec], path) ?? true;
    return `<label class="switch-row"><span><b>${title}</b><small>${esc(desc)}</small></span>
      <input type="checkbox" role="switch" aria-label="${title}" ${binding(sec,path)} ${on ? "checked" : ""}></label>`;
  }
  function tiles(path, choices, multi = false) {
    const selected = get(settings.config,path);
    return `<div class="tile-options">${choices.map(([value, symbol, title, desc]) => `<label class="option-tile">
      <input type="${multi ? "checkbox" : "radio"}" name="${path}" value="${value}" ${binding("config",path)}
        ${multi ? "data-list" : ""} ${(multi ? selected.includes(value) : value === selected) ? "checked" : ""}>
      <span class="tile-icon">${icon(symbol)}</span><span><b>${title}</b><small>${desc}</small></span>
      <span class="tile-check">${icon("check")}</span>
    </label>`).join("")}</div>`;
  }
  function publishPanel() {
    return section("发布模式", tiles("mode", [
      ["review", "shield", "逐条审核", "手动确认后才加入发布队列"],
      ["auto", "bolt", "自动发布", "无需人工确认，生成后直接入队"],
    ])) + section("数量上限", grid(
      number("limits.daily_publish_limit","每天回复目标","条 / 天",1,500) +
      number("limits.hourly_publish_limit","每小时发布上限","条 / 小时",1,500) +
      number("limits.daily_draft_limit","每日草稿上限","条 / 天",1,1000)
    ), "每天回复目标也是当天的发布上限，达到上限后暂停发送。") +
    section("发送频率", grid(
      pair("limits.review_min_interval_seconds","逐条审核间隔","秒") +
      pair("limits.min_publish_interval_minutes","自动发布间隔","分钟") +
      number("limits.burst_window_minutes","连续计时窗口","分钟",1,1440) +
      number("limits.burst_limit","窗口内最多发送","条",1,500), 2
    ), "两条回复之间的间隔在设定范围内随机选取。") +
    toggle("config","limits.ramp.enabled","逐步提高每日上限","按配置的灰度曲线分阶段增加发布额度。");
  }
  function monitorPanel() {
    return section("监测来源", tiles("monitor.feed_tabs", [
      ["replyTime","message","新评论","按最后回复时间查找活跃帖子"],
      ["postTime","inbox","新帖子","按发帖时间发现新主题"],
    ], true), "可同时监测两种来源，至少保留一项。") +
    section("监测频率", grid(
      number("monitor.feed_pages","每轮抓取页数","页",1,5) +
      number("monitor.max_watch_posts","同时观察的帖子上限","帖",1) +
      pair("monitor.poll_interval_seconds","列表轮询间隔","秒",5) +
      pair("monitor.watch_interval_seconds","观察刷新间隔","秒",5), 2
    )) + section("草稿触发条件", grid(
      number("monitor.trigger_min_comments","最低评论数","条",1,2000) +
      number("monitor.trigger_min_pages","最低评论页数","页",1,200) +
      pair("monitor.trigger_jitter_seconds","触发后随机等待","秒") +
      number("monitor.stale_after_minutes","草稿超时提醒","分钟",1), 2
    ));
  }
  function checkinPanel() {
    const c = settings.config.checkin || {};
    const fixedField = `<div class="setting-control" data-checkin-fixed>
      <input type="time" ${binding("config","checkin.time")} aria-label="固定签到时间" required value="${esc(c.time || "08:30")}"></div>`;
    const windowField = `<div class="setting-control pair" data-checkin-random>
      <input type="time" ${binding("config","checkin.random_window")} data-index="0" aria-label="随机时间范围开始" required value="${esc(c.random_window?.[0] || "08:00")}">
      <span>至</span>
      <input type="time" ${binding("config","checkin.random_window")} data-index="1" aria-label="随机时间范围结束" required value="${esc(c.random_window?.[1] || "10:00")}">
    </div>`;
    return toggle("config","checkin.enabled","自动签到","每天自动在 NodeSeek 签到；常驻运行后生效，错过设定时间会自动补签。") +
      section("签到时间", tiles("checkin.time_mode", [
        ["fixed","clock","固定时间","每天在指定时间签到"],
        ["random","activity","随机时间","每天在时间范围内随机选一个时刻"],
      ])) +
      section("时间设置", grid(
        field("固定时间", fixedField) +
        field("随机时间范围", windowField, "每天在开始和结束时间之间随机选择一个时刻。"), 2
      )) +
      toggle("config","checkin.random","随机鸡腿签到","开启后使用「试试手气」随机鸡腿；关闭则为固定 5 鸡腿。") +
      section("重试规则", grid(
        number("checkin.retry_minutes","失败重试间隔","分钟",1,1440) +
        number("checkin.max_attempts","每天最多尝试","次",1,50), 2
      ), "签到前会先检查今日状态，已签到不会重复提交。");
  }
  function syncCheckinMode() {
    const mode = $('input[name="checkin.time_mode"]:checked')?.value || "fixed";
    $$("[data-checkin-fixed]").forEach(el => { el.closest(".setting-field").hidden = mode !== "fixed"; });
    $$("[data-checkin-random]").forEach(el => { el.closest(".setting-field").hidden = mode !== "random"; });
  }
  function retentionPanel() {
    return toggle("config","retention.enabled","定时清理过期数据","常驻运行时按设定间隔自动清理；暂停或熔断期间也会执行。") +
      section("保留策略", grid(
        number("retention.days","审核记录保留天数","天",1,3650) +
        number("retention.interval_hours","自动清理间隔","小时",1,168), 2
      ), "超过保留天数的已处理草稿、反馈记录、审计日志、帖子快照和过期登录会话会被删除；待审核与发布队列中的草稿不受影响。") +
      `<section class="setting-block retention-cleanup">
        <div class="retention-cleanup-row">
          <div class="retention-cleanup-copy">
            <h3>立即清理</h3>
            <p class="help">按上方已填写的保留天数立即清理一次，此操作不可撤销。</p>
            <p class="help retention-result" id="cleanup-result" role="status" hidden></p>
          </div>
          <button class="btn" type="button" id="btn-cleanup-now">${icon("trash")}立即清理过期数据</button>
        </div>
      </section>`;
  }
  function boardPanel() {
    const boards = settings.interests.boards;
    const options = [...new Set([...settings.options.boards.map(b => b.name), ...boards.include, ...boards.exclude])];
    const row = (key, title, desc) => {
      const list = boards[key];
      return `<section class="setting-block boards" data-board="${key}">
        <div class="row"><h3>${title}<span class="num">${list.length}</span></h3>
          <button class="text-action" data-clear="${key}">清空选择</button></div>
        <p class="help">${desc}</p>
        <div class="board-grid">${options.map(v => `<label class="board">
          <input ${binding("interests","boards."+key)} data-list type="checkbox" value="${esc(v)}" ${list.includes(v) ? "checked" : ""}>
          ${icon("check")}${esc(v)}</label>`).join("")}</div></section>`;
    };
    return row("include","只监测所选板块","留空时监测所有未排除的板块。") +
      row("exclude","排除板块","跳过这些板块的帖子。同一板块只能出现在一组中。") +
      section("其他筛选条件", grid(
        number("screening.min_interest_score","最低兴趣分","",0,2,{step:"any"}) +
        number("screening.author_cooldown_hours","同作者冷却时间","小时",0,720,{step:"any"}) +
        number("screening.max_context_comments","上下文回复上限","条",1,200)
      ));
  }

  // 词条始终按数组提交。整句风格说明仅按换行分隔，保留句内的逗号和空格。
  const unique = values => [...new Set(values.map(s => s.trim()).filter(Boolean))];
  function splitWords(editor, text) {
    const kind = editor.dataset.kind;
    const separator = kind === "sentence" ? /\r?\n/ : kind === "stickers" ? /[\s,，、]+/ : /[\r\n,，、;；]+/;
    return unique(text.split(separator));
  }
  function tags(sec, path, title, hint = "", color = "blue", kind = "word") {
    const values = get(settings[sec],path) || [];
    const placeholder = kind === "stickers" ? "添加表情" : kind === "sentence" ? "添加条目" :
      sec === "quick_replies" ? "添加短语" : sec === "interests" ? "添加关键词" : "添加词条";
    return `<section class="setting-block tag-editor tone-${color}" ${binding(sec,path)} data-kind="${kind}" data-title="${esc(title)}">
      <div class="row"><h3>${esc(title)}<span class="num">${values.length}</span></h3>
        <button class="text-action" data-bulk>${icon("pen")}批量编辑</button></div>
      ${hint ? `<p class="help">${esc(hint)}</p>` : ""}
      <div class="tokens">${tokenList(values)}
        <label class="add-token">${icon("plus")}<input aria-label="添加${esc(title)}" autocomplete="off" placeholder="${placeholder}"></label>
      </div></section>`;
  }
  const tokenList = values => values.map(v => `<span class="token"><span>${esc(v)}</span>
    <button data-remove aria-label="移除${esc(v)}">${icon("x")}</button></span>`).join("");
  const words = editor => $$(".token > span", editor).map(el => el.textContent);
  function keywordsPanel() {
    return tags("interests","keywords.include","必须包含","标题或正文至少匹配一个词，留空则不限制。") +
      tags("interests","keywords.exclude","排除关键词","标题或正文命中任一词时跳过。","slate") +
      tags("interests","sensitive_keywords","敏感话题词","同时检查帖子和回复内容，命中时拦截。","rose") +
      tags("interests","risky_topics","风险话题词","标题、正文或板块命中任一词时跳过。","amber");
  }
  function generationPanel() {
    return section("候选回复", grid(
      number("generation.candidates","生成候选数","条",1,20) +
      number("generation.temperature","采样温度","",0,2,{step:"any"}) +
      ratio("generation.kaomoji_probability","表情或颜文字概率") +
      number("generation.max_length_chars","单句最大字数","字",2,200) +
      number("generation.short_reply_max_chars","短句字数上限","字",1,200)
    )) + section("AI 味检测", grid(
      ratio("generation.ai_taste_soft_threshold","改写或降权阈值") +
      ratio("generation.ai_taste_threshold","淘汰阈值"), 2
    )) + toggle("config","generation.llm_judge_enabled","模型复审","额外调用模型检查 AI 味，生成时间会增加。") +
      section("重复内容检测", grid(
        number("generation.dedupe_recent_count","检查最近回复","条",1) +
        ratio("generation.dedupe_jaccard_threshold","Jaccard 相似度阈值") +
        ratio("generation.dedupe_edit_ratio_threshold","编辑相似度阈值")
      ));
  }
  const select = (title, attrs, options, value) => `<div class="select-wrap"><select class="choice-select" aria-label="${esc(title)}" ${attrs}>
    ${options.map(([key, name]) => `<option value="${esc(key)}" ${key === value ? "selected" : ""}>${esc(name)}</option>`).join("")}
    </select>${icon("down")}</div>`;
  function personaPanel() {
    const p = settings.persona;
    return section("身份描述", `<textarea ${binding("persona","identity")} aria-label="身份描述" rows="3">${esc(p.identity)}</textarea>`) +
      tags("persona","tone","说话方式","","blue","sentence") +
      tags("persona","sentence_endings","常用句尾") +
      tags("persona","favorite_words","常用词") +
      tags("persona","avoid_words","禁用词","","rose") +
      tags("persona","avoid_styles","避免的表达方式","","slate","sentence") +
      section("篇幅与表情",grid(
        ratio("length_preference.short","短句占比","persona") +
        ratio("length_preference.ultra_short","超短句占比","persona") +
        field("表情风格",select("表情风格",binding("persona","kaomoji.style"),
          [["site","站内表情优先"],["mixed","站内表情和 ASCII"],["ascii","仅 ASCII 颜文字"]], p.kaomoji?.style))
      )) + toggle("persona","kaomoji.enabled","启用表情与颜文字","用于模型生成的候选回复。");
  }
  function quickPanel() {
    const groups = Object.entries(settings.quick_replies.groups || {});
    return toggle("quick_replies","enabled","启用本地短评","用词库生成一条备选回复，无需调用模型。") +
      section("短评分类",grid(
        field("当前词组",select("当前词组",'id="quick-select"',groups.map(([id,g]) => [id,g.name]),groups[0]?.[0])) +
        ratio("sticker_probability","附带站内表情概率","quick_replies"), 2
      )) + groups.map(([id],i) => `<div data-quick="${esc(id)}" ${i ? "hidden" : ""}>
          ${tags("quick_replies",`groups.${id}.stickers`,"站内表情","输入表情代码（如 :xhj024:），多个代码用空格或逗号分隔。","blue","stickers")}
          ${tags("quick_replies",`groups.${id}.phrases`,"候选短语","每条最多 40 个字，不含标点。","slate")}
          ${tags("quick_replies",`groups.${id}.fallback_phrases`,"兜底短语","从本组候选短语中选择，用于没有明确分类的帖子。")}
        </div>`).join("");
  }

  // ---------- API 与模型 ----------
  const PUBLIC_SUFFIXES = new Set(["com.cn","net.cn","org.cn","gov.cn","edu.cn","co.uk","org.uk","ac.uk","co.jp","ne.jp","com.au","com.hk","com.tw","com.sg"]);
  const HOST_PREFIXES = new Set(["www","api","v1","chat","openai","llm","ai","gateway","proxy"]);
  function providerLabel(url) {
    let host = "";
    try { host = new URL(url).hostname.toLowerCase().replace(/^\.+|\.+$/g, ""); } catch (_) { host = ""; }
    if (!host) return "新服务";
    if (/^[\d.]+$/.test(host) || host.includes(":")) return host;
    const parts = host.split(".").filter(Boolean);
    if (!parts.length) return host;
    let rest = parts;
    if (parts.length >= 2) {
      const suffix = parts.slice(-2).join(".");
      rest = PUBLIC_SUFFIXES.has(suffix) ? parts.slice(0, -2) : parts.slice(0, -1);
    }
    while (rest.length > 1 && HOST_PREFIXES.has(rest[0])) rest = rest.slice(1);
    return rest[rest.length - 1] || parts[0] || host;
  }
  function newLlmState() {
    const cfg = settings.config.llm || {};
    return {
      endpoints: (cfg.endpoints || []).map(e => ({
        id: e.id, base_url: e.base_url || "", api_key_env: e.api_key_env || "",
        key: "", models: null, testedBase: "", status: "", error: "", loading: false,
      })),
      candidates: (cfg.candidates || []).map(c => ({
        endpoint_id: c.endpoint_id, model: c.model, enabled: c.enabled !== false,
        extra_body: c.extra_body || {}, timeout_seconds: c.timeout_seconds ?? null,
      })),
    };
  }
  function syncLlmDom() {
    if (!llm) return;
    $$("[data-llm-endpoint]").forEach(card => {
      const ep = llm.endpoints.find(e => e.id === card.dataset.llmEndpoint);
      if (!ep) return;
      const base = $("[data-llm-base]", card);
      const key = $("[data-llm-key]", card);
      if (base) ep.base_url = base.value.trim();
      if (key) ep.key = key.value.trim();
    });
    const timeout = $('[data-p="llm.timeout_seconds"]');
    const retries = $('[data-p="llm.max_retries_per_provider"]');
    if (timeout && timeout.value !== "") settings.config.llm.timeout_seconds = Number(timeout.value);
    if (retries && retries.value !== "") settings.config.llm.max_retries_per_provider = Number(retries.value);
  }
  function endpointLabel(ep) { return ep ? providerLabel(ep.base_url) : "未知服务"; }
  function endpointCard(ep, index) {
    const label = endpointLabel(ep);
    const envInfo = settings.env[ep.api_key_env] || {};
    const placeholder = envInfo.configured
      ? `已配置（${envInfo.hint || "已保存"}），留空保持不变`
      : "未配置，输入 API Key";
    let body = "";
    if (ep.status === "loading") {
      body = `<p class="llm-test-status loading" role="status">${icon("refresh")}正在测试接口并获取模型…</p>`;
    } else if (ep.status === "error") {
      body = `<p class="llm-test-status error" role="alert">${esc(ep.error || "测试失败")}</p>`;
    } else if (ep.status === "ok") {
      const models = ep.models || [];
      const selected = new Set(llm.candidates.filter(c => c.endpoint_id === ep.id).map(c => c.model));
      body = `<div class="llm-models">
        <div class="row llm-models-head">
          <span class="llm-models-title">可用模型<span class="num">${models.length}</span></span>
          ${models.length > 8 ? `<label class="llm-filter">${icon("search")}<input type="search" data-llm-filter="${esc(ep.id)}" placeholder="筛选模型" aria-label="筛选 ${esc(label)} 的模型" autocomplete="off"></label>` : ""}
        </div>
        ${models.length ? `<div class="llm-model-grid">${models.map(m => `<label class="llm-model-option" data-model="${esc(m)}">
          <input type="checkbox" data-llm-model data-llm-endpoint-id="${esc(ep.id)}" value="${esc(m)}" ${selected.has(m) ? "checked" : ""}>
          <span class="llm-model-check">${icon("check")}</span><span class="llm-model-name">${esc(m)}</span></label>`).join("")}</div>`
          : `<p class="help">接口返回的模型列表为空，请确认该服务支持 OpenAI 的 /models 接口。</p>`}
      </div>`;
    }
    return `<article class="llm-endpoint" data-llm-endpoint="${esc(ep.id)}">
      <div class="row llm-endpoint-head">
        <div class="llm-endpoint-title">
          <span class="llm-badge">${esc(label)}</span>
          <span class="llm-endpoint-index">服务 ${index + 1}</span>
        </div>
        <button class="text-action" type="button" data-llm-remove-endpoint="${esc(ep.id)}">${icon("x")}移除</button>
      </div>
      <div class="form-grid cols-2 llm-endpoint-fields">
        ${field("Base URL", `<div class="setting-control">${icon("link")}<input type="url" data-llm-base aria-label="${esc(label)} Base URL" required placeholder="https://api.example.com/v1" value="${esc(ep.base_url)}" spellcheck="false"></div>`)}
        ${field("API Key", `<div class="setting-control">${icon("key")}<input type="password" data-llm-key data-s="env" data-p="${esc(ep.api_key_env)}" aria-label="${esc(label)} API Key" autocomplete="new-password" placeholder="${esc(placeholder)}" value="${esc(ep.key)}"></div>`, "保存在本机 .env，留空保持原值。")}
      </div>
      <div class="llm-endpoint-actions">
        <button class="btn llm-test-btn" type="button" data-llm-test="${esc(ep.id)}" ${ep.loading ? "disabled" : ""}>${icon("refresh")}${ep.loading ? "测试中…" : "测试并获取模型"}</button>
        ${ep.status === "ok" ? `<span class="llm-test-status ok">${icon("check")}连接成功，发现 ${ep.models?.length || 0} 个模型</span>` : ""}
      </div>
      ${body}
    </article>`;
  }
  function candidatesHtml() {
    if (!llm || !llm.candidates.length) {
      return `<div class="llm-empty">${icon("layers")}<span>还没有候选模型，先在上方测试服务并勾选要使用的模型。</span></div>`;
    }
    return llm.candidates.map((c, i) => {
      const ep = llm.endpoints.find(e => e.id === c.endpoint_id);
      const label = endpointLabel(ep);
      return `<div class="llm-candidate" data-llm-candidate="${i}">
        <span class="llm-order" aria-hidden="true">${i + 1}</span>
        <span class="llm-badge" title="${esc(ep?.base_url || "")}">${esc(label)}</span>
        <span class="llm-candidate-model" title="${esc(c.model)}">${esc(c.model)}</span>
        <span class="llm-candidate-actions">
          <button class="icon-btn" type="button" data-llm-up="${i}" aria-label="上移 ${esc(c.model)}" title="上移" ${i === 0 ? "disabled" : ""}>${icon("up")}</button>
          <button class="icon-btn" type="button" data-llm-down="${i}" aria-label="下移 ${esc(c.model)}" title="下移" ${i === llm.candidates.length - 1 ? "disabled" : ""}>${icon("down")}</button>
          <button class="icon-btn danger" type="button" data-llm-remove-candidate="${i}" aria-label="移除 ${esc(c.model)}" title="移除">${icon("x")}</button>
        </span>
      </div>`;
    }).join("");
  }
  function modelsPanel() {
    const endpoints = llm?.endpoints || [];
    const cards = endpoints.length
      ? endpoints.map(endpointCard).join("")
      : `<div class="llm-empty">${icon("link")}<span>还没有添加模型服务。点击下方按钮添加一个 OpenAI 兼容接口。</span></div>`;
    return section("模型服务",
      `<div class="llm-endpoints">${cards}</div>
       <button class="btn llm-add-btn" type="button" data-llm-add-endpoint>${icon("plus")}添加服务商</button>`,
      "支持多个 Base URL，每个服务可填写独立的 API Key；密钥只保存到本机 .env 文件。") +
      section("候选模型", `<div id="llm-candidates" class="llm-candidates">${candidatesHtml()}</div>`,
        "按从上到下的顺序依次尝试，失败时自动切换到下一个模型；重名模型通过提供商标签区分。") +
      section("请求策略", grid(
        number("llm.timeout_seconds","请求超时","秒",1,600,{step:"any"}) +
        number("llm.max_retries_per_provider","单个模型失败重试","次",0,10), 2
      ));
  }
  function renderModelsPanel() {
    const panel = $("#settings-models");
    if (!panel) return;
    panel.innerHTML = modelsPanel();
    syncModelCheckboxes();
  }
  function renderLlmCandidates() {
    const box = $("#llm-candidates");
    if (box) box.innerHTML = candidatesHtml();
    syncModelCheckboxes();
  }
  function syncModelCheckboxes() {
    if (!llm) return;
    const selected = new Set(llm.candidates.map(c => `${c.endpoint_id}\u0000${c.model}`));
    $$("[data-llm-model]").forEach(input => {
      input.checked = selected.has(`${input.dataset.llmEndpointId}\u0000${input.value}`);
    });
  }
  async function testLlmEndpoint(id) {
    syncLlmDom();
    const ep = llm.endpoints.find(e => e.id === id);
    if (!ep) return;
    const base = (ep.base_url || "").trim();
    if (!base) {
      ep.status = "error"; ep.error = "请先填写 Base URL";
      renderModelsPanel();
      return;
    }
    ep.loading = true; ep.status = "loading"; ep.error = "";
    renderModelsPanel();
    let res;
    try {
      res = await api("settings/llm/models", { base_url: base, api_key: ep.key || "", api_key_env: ep.api_key_env });
    } catch (e) {
      res = { ok: false, error: e.message };
    }
    const current = llm.endpoints.find(e => e.id === id);
    if (!current) return;
    current.loading = false;
    if (res && res.ok) {
      current.status = "ok"; current.models = res.models || [];
      current.testedBase = base.replace(/\/+$/, ""); current.error = "";
    } else {
      current.status = "error"; current.error = (res && res.error) || "测试失败"; current.models = null;
    }
    renderModelsPanel();
  }

  function render() {
    llm = newLlmState();
    const panels = { limits: publishPanel, monitor: monitorPanel, checkin: checkinPanel, retention: retentionPanel,
      boards: boardPanel, keywords: keywordsPanel, generation: generationPanel, persona: personaPanel, quick: quickPanel, models: modelsPanel };
    root.innerHTML = `<div class="settings-layout">
      <aside class="panel settings-nav">
        <h1>设置</h1>
        <nav aria-label="设置分类">${pages.map(([key,symbol,title]) =>
          `${key === "generation" || key === "models" ? "<hr>" : ""}<button data-page="${key}" aria-controls="settings-${key}">
            ${icon(symbol)}${title}<span class="dirty-mark" hidden aria-label="有未保存的更改"></span></button>`).join("")}</nav>
      </aside>
      <div class="panel settings-body">
        <div class="settings-toolbar">
          <div class="setting-heading"><h2 id="page-title"></h2><span id="save-state" role="status"></span></div>
          <div class="settings-actions">
            <button class="btn" id="btn-settings-reload" aria-label="重新载入" title="重新载入已保存的设置">${icon("refresh")}<span>重新载入</span></button>
            <button class="btn primary" id="btn-settings-save">${icon("save")}保存更改</button>
          </div>
        </div>
        <div id="settings-error" class="notice danger" hidden role="alert"></div>
        <div class="settings-panels">
          ${pages.map(([key]) => `<section hidden data-panel="${key}" id="settings-${key}" aria-labelledby="page-title">
            ${panels[key]()}</section>`).join("")}
        </div>
      </div>
    </div>
    <dialog id="bulk-dialog" aria-labelledby="bulk-title">
      <div class="row"><h2 id="bulk-title"></h2><button class="icon-btn" aria-label="关闭" data-close>${icon("x")}</button></div>
      <p id="bulk-help"></p>
      <textarea id="bulk-text" rows="9" aria-label="批量编辑内容" spellcheck="false"></textarea>
      <div class="dialog-actions"><span id="bulk-count"></span><button class="btn" data-close>取消</button>
        <button class="btn primary" id="bulk-apply">应用到列表</button></div>
    </dialog>`;
    updateBoards();
    syncCheckinMode();
    $$("[data-quick]").forEach(updateFallback);
    baseline = collect();
    show(current, false);
    updateDirty();
  }
  function show(page, scroll = true) {
    current = page;
    if (!root.hidden && location.hash !== "#settings/" + page) history.replaceState(null, "", "#settings/" + page);
    $$(".settings-nav button").forEach(b => {
      if (b.dataset.page === page) b.setAttribute("aria-current","page");
      else b.removeAttribute("aria-current");
    });
    $("#page-title").textContent = pages.find(([key]) => key === page)[2];
    $$("[data-panel]").forEach(p => p.hidden = p.dataset.panel !== current);
    if (scroll) window.scrollTo(0,0);
  }
  function showGroup(id) {
    $("#quick-select").value = id;
    $$("[data-quick]").forEach(el => el.hidden = el.dataset.quick !== id);
  }
  function updateBoards() {
    $$(".boards").forEach(group => {
      const count = $$("input:checked", group).length;
      $(".num",group).textContent = count;
      $("[data-clear]",group).disabled = !count;
    });
  }
  function updateFallback(group) {
    const editor = $('[data-p$=".fallback_phrases"]',group);
    const pool = words($('[data-p$=".phrases"]',group));
    const selected = words(editor).filter(v => pool.includes(v));
    const options = pool.filter(v => !selected.includes(v));
    $(".num",editor).textContent = selected.length;
    $(".tokens",editor).innerHTML = tokenList(selected) +
      (options.length ? select("选择兜底短语","data-fallback", [["","＋ 从候选中添加"],...options.map(v => [v,v])],"") : "");
  }

  function replaceTags(editor, values) {
    const group = editor.closest("[data-quick]");
    const pool = group && words($('[data-p$=".phrases"]', group));
    if (editor.dataset.p.endsWith(".fallback_phrases") && values.some(v => !pool.includes(v))) {
      return "兜底短语必须来自本组的候选短语";
    }
    if (editor.dataset.kind === "stickers" && values.some(v => !/^:[a-z]{1,8}\d{1,5}:$/.test(v))) {
      return "表情代码格式应类似 :xhj024:";
    }
    if (group && editor.dataset.kind !== "stickers" &&
        values.some(v => Array.from(v).length > 40 || /[，,。.；;！!？?、…~～:：()（）\[\]【】「」『』"'“”‘’]/.test(v))) {
      return "每条短语应在 40 字以内，且不含标点";
    }
    if (group && !editor.dataset.p.endsWith(".fallback_phrases") && !values.length) {
      return "每组至少保留一个表情和一条短语";
    }
    const existing = words(editor);
    const extending = existing.every((v,i) => v === values[i]);
    if (!extending) $$(".token",editor).forEach(tag => tag.remove());
    const addControl = $(".add-token, .select-wrap",editor);
    const tokens = tokenList(extending ? values.slice(existing.length) : values);
    if (addControl) addControl.insertAdjacentHTML("beforebegin", tokens);
    else $(".tokens",editor).insertAdjacentHTML("beforeend", tokens);
    $(".num",editor).textContent = values.length;
    if (group && editor.dataset.kind !== "stickers") updateFallback(group);
    return "";
  }
  function commit(input, explicit = false) {
    const editor = input.closest(".tag-editor");
    const before = words(editor);
    const extra = splitWords(editor, input.value);
    const values = unique([...before,...extra]);
    const error = replaceTags(editor,values);
    input.setCustomValidity(error);
    if (error) {
      toast(error);
      return false;
    }
    if (explicit && extra.length && before.length === values.length) toast("词条已在列表中");
    input.value = "";
    return true;
  }
  function openBulk(editor) {
    bulkTarget = editor;
    $("#bulk-title").textContent = "批量编辑 · " + editor.dataset.title;
    $("#bulk-help").textContent = editor.dataset.kind === "sentence" ? "每行一条，自动去重。应用后请保存更改。" :
      "可用换行或逗号分隔。自动去重，应用后请保存更改。";
    $("#bulk-text").value = words(editor).join("\n");
    $("#bulk-count").textContent = `共 ${words(editor).length} 项`;
    $("#bulk-dialog").showModal();
    $("#bulk-text").focus();
  }

  function setPath(obj, path, value) {
    const keys = path.split(".");
    const last = keys.pop();
    for (const key of keys) obj = obj[key] ??= {};
    obj[last] = value;
  }
  function collect() {
    syncLlmDom();
    const payload = { config: {}, interests: {}, persona: {}, quick_replies: {}, env: {} };
    $$("[data-s]").forEach(el => {
      const { s, p, index, scale } = el.dataset;
      const obj = payload[s];
      if (el.hasAttribute("data-list")) {
        const items = get(obj,p) || [];
        if (el.checked) items.push(el.value);
        setPath(obj,p,items);
        return;
      }
      if (index != null) {
        const items = [...(get(obj,p) || [])];
        items[Number(index)] = el.value === "" ? null : el.type === "time" ? el.value : Number(el.value);
        setPath(obj,p,items);
        return;
      }
      if (el.type === "radio" && !el.checked) return;
      if (s === "env" && !el.value.trim()) return;
      let value = el.value;
      if (el.classList.contains("tag-editor")) value = words(el);
      else if (el.type === "checkbox") value = el.checked;
      else if (el.type === "number") value = el.value === "" ? null : Number(el.value) / Number(scale || 1);
      else if (el.type === "password") value = el.value.trim();
      setPath(obj,p,value);
    });

    if (llm) {
      const cfgLlm = payload.config.llm || (payload.config.llm = {});
      cfgLlm.endpoints = llm.endpoints.map(e => ({
        id: e.id,
        base_url: (e.base_url || "").trim().replace(/\/+$/, ""),
        api_key_env: e.api_key_env,
      }));
      cfgLlm.candidates = llm.candidates.map(c => ({
        endpoint_id: c.endpoint_id,
        model: c.model,
        enabled: c.enabled !== false,
        extra_body: c.extra_body || {},
        timeout_seconds: c.timeout_seconds ?? null,
      }));
    }
    return payload;
  }
  // 不跨分类回写未修改的字段，避免覆盖其他窗口刚保存的配置。
  function diff(now, saved) {
    const changes = {};
    for (const [key,value] of Object.entries(now)) {
      if (Array.isArray(value)) {
        if (JSON.stringify(value) !== JSON.stringify(saved?.[key])) changes[key] = value;
      } else if (value && typeof value === "object") {
        const nested = diff(value,saved?.[key]);
        if (Object.keys(nested).length) changes[key] = nested;
      } else if (value !== saved?.[key]) changes[key] = value;
    }
    return changes;
  }
  function updateDirty() {
    const changes = diff(collect(),baseline);
    const dirty = new Set();
    $$("[data-s]").forEach(el => {
      if (get(changes[el.dataset.s],el.dataset.p) !== undefined) dirty.add(el.closest("[data-panel]").dataset.panel);
    });
    $$(".add-token input").forEach(el => { if (el.value.trim()) dirty.add(el.closest("[data-panel]").dataset.panel); });
    if (changes.config?.llm) dirty.add("models");
    $$(".settings-nav button").forEach(b => $(".dirty-mark",b).hidden = !dirty.has(b.dataset.page));
    $("#save-state").textContent = dirty.size ? "未保存" : "";
    $("#btn-settings-save").disabled = busy || !dirty.size;
    return dirty.size;
  }

  function validate() {
    for (const input of $$(".setting-control input")) {
      input.setCustomValidity("");
      if (input.dataset.index === "1") {
        const first = $("input", input.parentElement);
        if (input.type === "time" && first?.type === "time") {
          if (input.value && first.value && input.value <= first.value) input.setCustomValidity("结束时间必须晚于开始时间");
        } else if (Number(input.value) < Number(first.value)) {
          input.setCustomValidity("最大值不能小于最小值");
        }
      }
      if (input.dataset.p === "generation.short_reply_max_chars" &&
          Number(input.value) > Number($('[data-p="generation.max_length_chars"]').value)) {
        input.setCustomValidity("短句上限不能大于单句最大字数");
      }
      if (input.required && input.value && !input.value.trim()) input.setCustomValidity("请填写有效内容");
    }
    const invalid = $$("input").find(el => !el.validity.valid);
    if (!invalid) return true;
    show(invalid.closest("[data-panel]").dataset.panel);
    const group = invalid.closest("[data-quick]");
    if (group) showGroup(group.dataset.quick);
    invalid.scrollIntoView({block:"center"});
    invalid.reportValidity();
    return false;
  }
  function lock(value) {
    busy = value;
    $(".settings-layout").inert = value;
    $("#btn-settings-save").disabled = true;
    if (!value) updateDirty();
  }
  async function save() {
    if (busy || !settings) return;
    $$(".add-token input").filter(el => el.value.trim()).forEach(el => commit(el));
    if (!validate()) return;
    const snapshot = collect(), changes = diff(snapshot,baseline);
    if (!Object.keys(changes).length) { updateDirty(); return; }
    if (changes.config?.mode === "auto" && !confirm("保存后，新回复将无需人工确认即可进入发布队列。确认开启自动发布吗？")) return;
    lock(true);
    $("#save-state").textContent = "保存中…";
    $("#settings-error").hidden = true;
    let completed = 0;
    try {
      for (const [section, patch] of Object.entries(changes)) {
        const res = await api("settings/"+section, patch);
        settings[section] = res.settings[section];
        if (section === "env") {
          $$("[data-s=env]").forEach(el => {
            const info = settings.env[el.dataset.p];
            el.value = "";
            el.placeholder = info?.configured
              ? `已配置（${info.hint || "已保存"}），留空保持不变`
              : "未配置，输入 API Key";
          });
          baseline.env = {};
        } else baseline[section] = snapshot[section];
        completed++;
      }
      if (llm) llm.endpoints.forEach(e => { e.key = ""; });
      toast("设置已保存");
    } catch (err) {
      const error = $("#settings-error");
      error.hidden = false;
      error.textContent = (completed ? "部分设置已保存，其余设置保存失败 · " : "保存失败 · ") + err.message;
      error.scrollIntoView({block:"center"});
    } finally {
      lock(false);
      if (completed) refresh();
    }
  }
  async function cleanupNow() {
    if (busy) return;
    const input = $('[data-p="retention.days"]');
    const days = Number(input?.value || 30);
    if (!input?.checkValidity() || !Number.isInteger(days) || days < 1 || days > 3650) {
      if (input) { input.reportValidity(); }
      return;
    }
    if (!confirm(`确认立即清理超过 ${days} 天的过期数据吗？此操作不可撤销。`)) return;
    const btn = $("#btn-cleanup-now"), status = $("#cleanup-result");
    btn.disabled = true;
    status.hidden = false;
    status.textContent = "正在清理…";
    try {
      const res = await api("maintenance/cleanup", { days });
      status.textContent = `已清理 ${res.total} 条（草稿 ${res.drafts} · 反馈 ${res.feedback} · 日志 ${res.audit_log} · 快照 ${res.post_snapshots} · 会话 ${res.sessions} · 超时草稿 ${res.stale_drafts}）`;
      toast(`已清理 ${res.total} 条过期数据`);
      refresh();
    } catch (e) {
      status.textContent = "清理失败 · " + e.message;
      toast("清理失败 · " + e.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function open(force = false) {
    if (busy) return;
    if (settings && !force) return show(current);
    if (settings && updateDirty() && !confirm("重新载入会放弃未保存的更改。继续吗？")) return;
    busy = true;
    if (!settings) root.innerHTML = '<div class="panel empty">正在加载设置…</div>';
    else lock(true);
    try {
      settings = await api("settings");
      render();
      if (force) toast("已重新载入设置");
    } catch (e) {
      if (baseline) toast("加载失败 · " + e.message);
      else {
        settings = null;
        root.innerHTML = `<div class="panel empty">设置加载失败 · ${esc(e.message)}<button class="btn" id="btn-settings-reload">重试</button></div>`;
      }
    } finally {
      busy = false;
      if (baseline) lock(false);
    }
  }

  root.addEventListener("click", ev => {
    const b = ev.target.closest("button");
    if (!b || busy) return;
    if (b.id === "btn-settings-reload") return open(true);
    if (b.id === "btn-settings-save") return save();
    if (b.id === "btn-cleanup-now") return cleanupNow();
    if (b.dataset.page) return show(b.dataset.page);
    if (b.hasAttribute("data-llm-test")) return testLlmEndpoint(b.dataset.llmTest);
    if (b.hasAttribute("data-llm-add-endpoint")) {
      syncLlmDom();
      const usedIds = new Set(llm.endpoints.map(e => e.id));
      let n = 1; while (usedIds.has("ep" + n)) n++;
      const usedEnv = new Set([...llm.endpoints.map(e => e.api_key_env), ...Object.keys(settings.env || {})]);
      let k = 1; while (usedEnv.has("NSBOT_LLM_KEY_" + k)) k++;
      llm.endpoints.push({ id: "ep" + n, base_url: "", api_key_env: "NSBOT_LLM_KEY_" + k,
        key: "", models: null, testedBase: "", status: "", error: "", loading: false });
      renderModelsPanel();
    } else if (b.hasAttribute("data-llm-remove-endpoint")) {
      syncLlmDom();
      const id = b.dataset.llmRemoveEndpoint;
      const used = llm.candidates.filter(c => c.endpoint_id === id).length;
      if (used && !confirm(`移除该服务会同时移除它的 ${used} 个候选模型，继续吗？`)) return;
      llm.endpoints = llm.endpoints.filter(e => e.id !== id);
      llm.candidates = llm.candidates.filter(c => c.endpoint_id !== id);
      renderModelsPanel();
    } else if (b.hasAttribute("data-llm-up") || b.hasAttribute("data-llm-down")) {
      syncLlmDom();
      const i = Number(b.dataset.llmUp ?? b.dataset.llmDown);
      const j = b.hasAttribute("data-llm-up") ? i - 1 : i + 1;
      if (j >= 0 && j < llm.candidates.length) {
        [llm.candidates[i], llm.candidates[j]] = [llm.candidates[j], llm.candidates[i]];
        renderLlmCandidates();
      }
    } else if (b.hasAttribute("data-llm-remove-candidate")) {
      syncLlmDom();
      const i = Number(b.dataset.llmRemoveCandidate);
      if (i >= 0 && i < llm.candidates.length) {
        llm.candidates.splice(i, 1);
        renderLlmCandidates();
      }
    } else if (b.dataset.clear) {
      $$("input",b.closest(".boards")).forEach(input => input.checked = false);
      updateBoards();
    } else if (b.hasAttribute("data-remove")) {
      const editor = b.closest(".tag-editor");
      const error = replaceTags(editor, words(editor).filter(v => v !== $("span",b.parentElement).textContent));
      if (error) toast(error);
    } else if (b.hasAttribute("data-bulk")) {
      return openBulk(b.closest(".tag-editor"));
    } else if (b.id === "bulk-apply") {
      const error = replaceTags(bulkTarget, splitWords(bulkTarget,$("#bulk-text").value));
      if (error) { $("#bulk-count").textContent = error; return; }
      const input = $(".add-token input", bulkTarget);
      if (input) { input.value = ""; input.setCustomValidity(""); }
      $("#bulk-dialog").close();
    } else return;
    updateDirty();
  });
  root.addEventListener("change", ev => {
    const el = ev.target;
    if (el.id === "quick-select") return showGroup(el.value);
    if (el.matches("[data-llm-model]")) {
      syncLlmDom();
      const endpointId = el.dataset.llmEndpointId, model = el.value;
      const idx = llm.candidates.findIndex(c => c.endpoint_id === endpointId && c.model === model);
      if (el.checked && idx < 0) {
        llm.candidates.push({ endpoint_id: endpointId, model, enabled: true, extra_body: {}, timeout_seconds: null });
      } else if (!el.checked && idx >= 0) {
        llm.candidates.splice(idx, 1);
      }
      renderLlmCandidates();
      updateDirty();
      return;
    }
    if (el.hasAttribute("data-fallback") && el.value) {
      const editor = el.closest(".tag-editor");
      replaceTags(editor, [...words(editor),el.value]);
    }
    if (el.closest(".boards")) {
      if (el.checked) {
        const other = $$(".boards input").find(item => item !== el && item.value === el.value && item.checked);
        if (other) { other.checked = false; toast("已将该板块移至当前分组"); }
      }
      updateBoards();
    }
    if (el.dataset.p === "monitor.feed_tabs" && !$('[data-p="monitor.feed_tabs"]:checked')) {
      el.checked = true;
      toast("至少保留一个监测来源");
    }
    if (el.dataset.p === "checkin.time_mode") syncCheckinMode();
    updateDirty();
  });
  root.addEventListener("input", ev => {
    const input = ev.target;
    if (input.id === "bulk-text") {
      $("#bulk-count").textContent = `共 ${splitWords(bulkTarget,input.value).length} 项`;
      return;
    }
    if (input.matches("[data-llm-filter]")) {
      const q = input.value.trim().toLowerCase();
      const card = input.closest("[data-llm-endpoint]");
      $$(".llm-model-option", card).forEach(el => {
        el.hidden = !!q && !(el.dataset.model || "").toLowerCase().includes(q);
      });
      return;
    }
    if (input.matches(".add-token input")) {
      input.setCustomValidity("");
      if (!ev.isComposing && input.closest(".tag-editor").dataset.kind !== "sentence" &&
          /[,，、;；]$/.test(input.value)) commit(input, true);
    }
    updateDirty();
  });
  root.addEventListener("keydown", ev => {
    if (ev.isComposing || ev.keyCode === 229) return;
    const input = ev.target;
    if (input.matches(".add-token input") && ev.key === "Enter") {
      ev.preventDefault();
      commit(input, true);
      updateDirty();
    }
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s" && !$("#bulk-dialog").open) {
      ev.preventDefault();
      save();
    }
  });
  root.addEventListener("focusout", ev => {
    const input = ev.target;
    if (!input.matches(".add-token input") || !input.value.trim()) return;
    if (commit(input)) updateDirty();
  });
  root.addEventListener("paste", ev => {
    const input = ev.target, value = ev.clipboardData.getData("text");
    if (!input.matches(".add-token input") || !/[\n\r]/.test(value)) return;
    ev.preventDefault();
    const editor = input.closest(".tag-editor");
    const combined = input.value.slice(0,input.selectionStart) + value + input.value.slice(input.selectionEnd);
    const error = replaceTags(editor,unique([...words(editor),...splitWords(editor,combined)]));
    if (error) return toast(error);
    input.value = "";
    input.setCustomValidity("");
    updateDirty();
  });
  window.addEventListener("beforeunload",ev => {
    if (window.nsbotConsole.state.leaving || !baseline || !updateDirty()) return;
    ev.preventDefault();
    ev.returnValue = true;
  });
  window.nsbotSettings = { open, save, collect };
  function followLink() {
    const section = pages.find(([key]) => location.hash === "#settings/" + key);
    if (!section) return;
    current = section[0];
    if (root.hidden) window.nsbotConsole.changeTab("settings");
    else if (settings) show(current);
  }
  window.addEventListener("hashchange", followLink);
  followLink();
})();
