# NodeSeek 站点侦察记录（Phase 0）

> 记录日期：2026-12-21。只包含公开页面与前端资源中观察到的结构，不包含任何 cookie / 密钥 / 个人信息。
> 站点可能改版；所有选择器与接口集中在 `src/nsbot/parsers.py` 与 `src/nsbot/client.py`，失败时会自动保存 debug HTML 到 `data/debug/`。

## 1. 列表页（只监测“新评论” tab）

- 切换逻辑：首页 `.sorter a[data-sort]`，“新评论”= `replyTime`（默认），“新帖子”= `postTime`。
- “新评论”tab：`https://www.nodeseek.com/?sortBy=replyTime`（每轮抓 2 页）。
- 已评论/已跳过/自己发的帖子：不重复生成，也不再展示；不限制评论数量。
- 分页：`https://www.nodeseek.com/page-2?sortBy=postTime`。
- 页面是服务端渲染（Vue SSR + base64 `__config__` 状态），curl_cffi `impersonate="chrome"` 可抓取；偶发 503/Cloudflare 挑战，客户端自动重试/退避，连续 3 次失败会熔断。
- 每条帖子：`li.post-list-item`
  - 标题/链接：`.post-title a` → `/post-<postId>-<page>`；置顶有 `svg use[href="#pin"]`。
  - 作者：`.info-author a`（`/space/<uid>`）。
  - 板块：`.post-category`（`/categories/<key>`）；板块清单：daily 日常、tech 技术、info 情报、review 测评、trade 交易、carpool 拼车、promotion 推广、life 生活、dev Dev、photo-share 贴图、expose 曝光、sandbox 沙盒。
  - 浏览数/评论数：`.info-views`、`.info-comments-count`（外层 `title="N comments"` 为实际评论数）。
  - 最近活动时间：`.info-last-comment-time time[datetime]`。

## 2. 帖子详情与楼层

- 地址：`https://www.nodeseek.com/post-<postId>-<page>`。
- 页面内嵌 `<script type="application/json">` 的 base64 状态（`__config__`）：
  - `postData.postId / postPage / postPageCount / title / category / categoryWord / views / locked / op / comments[]`
  - `commmentPerPage = 10`
- `postData.comments[]` 每条包含：`commentId, floorIndex, poster{name,uid,isOp,isMe}, time.createdDate, markdown, hot, pined, blocked, likeCount...`
- 楼层规则（实测 `post-1145174`，30 条评论）：
  - `floorIndex = 0` 是主楼（OP），正文在 `markdown`。
  - 第一页 = 主楼 + `#1`–`#10`；第二页从 `#11` 开始；第三页从 `#21` 开始。
  - `postPageCount = 3` 对应 30 条评论。即：**评论进入第二页 ⇔ `postPageCount >= 2` ⇔ `#11` 已存在（评论数 ≥ 11）**。
  - 触发条件按此实现：`trigger_min_pages: 2` 且 `trigger_min_comments: 11`。
- 第一页状态里可能包含来自其他页的热评（`hot: true`），解析时按 `floorIndex` 排序并按 `commentId/floorIndex` 去重。
- 站内表情：Markdown 里写作 `:<group><num>:`（如 `:xhj024:`、`:ac10:`），渲染为 `<img class="sticker" src="/static/image/sticker/<group>/<file>" alt="<group><num>">`。
  - 表情目录在 `/assets/markdownEditor-*.js` 的数组里：`ac` AC娘（149 个）、`yct` 洋葱头（22 个）、`xhj` 小黄鸡（32 个）、`emoji` Fluent（49 个）。
  - `nsbot learn stickers` 会拉取并解析进 `stickers` 表；只有带 tags 的站内表情会被自动选用，否则用本地 ASCII 颜文字（`pipeline/emoji.py`）。

## 3. 回复提交

来源：`/assets/markdownEditor-*.js` 前端代码（与站点编辑器一致）。

- 接口：`POST https://www.nodeseek.com/api/content/new-comment`
- Headers：`Content-Type: application/json`、`csrf-token: <16 位字母数字随机串>`（前端每次打开编辑器随机生成）
- Body：`{"content": "<markdown>", "mode": "new-comment", "postId": <int>}`
- 成功响应：`{"success": true, "redirect": "/post-<id>-<page>", "redirectHash": "#<floor>", ...}`；失败为 `{"success": false, "message": "..."}`。
- 登录依赖：登录 cookie（用 Cookie-Editor 从正常浏览器导出后执行 `nsbot import-cookies --browser chrome|edge` 写入 `data/storage_state.json`）。
- 回退：若 HTTP 提交被拦截（403/503/非 JSON 等），尝试在 Playwright 页面上下文里同源调用同一接口（`browser_fetch_comment`）；仍失败则标记失败并按熔断规则处理。

## 4. 登录与会话

- 站点首页 SSR 状态里登录用户为 `user` 对象（未登录为 `null`），`check_login()` 读取它判断登录态。
- `nsbot import-cookies` 读取 Cookie-Editor 导出的 Header String / JSON（剪贴板或 `--file`），写入 `data/storage_state.json`，并根据 `--browser` 同步本机 UA 到 `data/browser_ua.txt`。
- 登录后待确认项（首次登录时再核）：`/api/content/list-comments?uid=<本人uid>&page=N` 返回结构（用于 `nsbot learn history`，解析器已做宽松适配并在失败时保存 `data/debug/history_raw.json`）。

## 5. 每日签到

来源：签到页 `/board` 与前端 `/static/js/board.*.js`。

- 状态查询（只读）：`GET https://www.nodeseek.com/api/attendance/board?page=1`，返回 `{list, record, order, total}`；`record` 为 `null` 表示今日未签到，已签到时含 `gain`（今日获得鸡腿）等字段。
- 签到提交：`POST https://www.nodeseek.com/api/attendance?random=true|false`（无 body）。
  - `random=true` 对应页面的「试试手气」（随机鸡腿）；`random=false` 对应「鸡腿 x 5」（固定 5 鸡腿）。
  - 返回 `{success, message, current}`；成功时 `current` 为签到后的鸡腿余额，`message` 含获得数量；重复签到返回 `success=false`。
- `nsbot checkin` 默认按 `config/default.yaml` 的 `checkin.random`（默认 `true`）调用；`run` 常驻时在计划时间后自动执行一次，失败按 `retry_minutes` 重试。
- 计划时间支持 `checkin.time_mode: fixed`（`checkin.time`，默认 08:30，`site.timezone`）或 `random`（每天在 `checkin.random_window` 范围内以「日期 + 窗口」为种子随机选一个时刻，同一天内结果稳定）。重试间隔 `retry_minutes`、每日最多尝试 `max_attempts`。
