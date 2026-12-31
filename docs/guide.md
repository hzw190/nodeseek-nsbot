# nsbot 使用指南

[回到 README](../README.md) · [工作流程](#工作流程与默认值) · [登录](#登录与浏览器) · [模型](#模型接入) · [命令](#命令速查) · [部署](#服务器部署) · [排查问题](#常见问题)

第一次使用，可以先运行 `uv run nsbot ui` 熟悉控制台。准备好论坛账号和模型服务之后，再用 `uv run nsbot run` 启动后台任务。

## 工作流程与默认值

默认设置见 [config/default.yaml](../config/default.yaml)。如果列表里迟迟没有新草稿，先看看帖子走到了哪一步。

| 阶段 | 默认行为 |
| --- | --- |
| 发现 | 每隔 60–180 秒读一次「新评论」列表的前两页，按帖子 ID 去重。 |
| 观察 | 评论达到 11 条后，读取详情确认已有第二页。每轮最多核查 16 个帖子。置顶、锁定、自己发的或已参与的帖子会跳过。 |
| 筛选 | 再等 30–180 秒，按板块、关键词、话题和作者筛选。默认排除交易、拼车、推广、曝光，同一作者的冷却时间为 24 小时。 |
| 起草 | 结合正文、前两页中最多 25 条回复、风格样本和近期反馈，请模型给出 6 条候选。检查语气、安全性，以及与楼内回复和最近 200 条个人回复的相似度。 |
| 审核 | 主草稿可以直接改。备选区最多展示两条模型回复和一条本地短评。选择「稍后」只在当前页面暂时隐藏，刷新后仍可看到。 |
| 发布 | 轮到这条回复时，再检查帖子是否锁定、是否重复及内容是否合适。优先通过 HTTP 提交，部分失败场景会尝试浏览器提交。发送后回看原帖，核对楼层是否可见。 |

**为什么等到第 11 楼？** 为了让自己的回复尽量落在第二页或更后面，避开帖子首页。默认要同时满足 11 条评论和 2 页这两个条件，之后还会随机等待 30–180 秒。实际楼层取决于发送时已有多少条回复。这三项都能在「设置 → 帖子监测 → 草稿触发条件」里修改。

「AI 味」是对原稿用词和句式的提示。分数低也可能答非所问，尤其是楼主后来补充了新情况的时候。

**数量与间隔**可以在「设置 → 发布与限额」调整。每日统计默认按上海时区计算。

| 项目 | 默认值 |
| --- | --- |
| 每日生成 | 最多 100 条草稿，后来跳过的也计入 |
| 每日发布 | 最多 20 条，逐步提高上限功能默认关闭 |
| 滚动上限 | 过去 1 小时最多 20 条，过去 10 分钟最多 5 条 |
| 两条之间的间隔 | 逐条审核 4–8 分钟，自动发布 6–25 分钟 |

「暂停运行」只会停止监测与生成，不会阻止发布：已确认的回复仍会按发布队列和限额继续发送。恢复运行前，记得先看一眼「发布队列」。

## 登录与浏览器

### 控制台口令

控制台默认监听 [127.0.0.1:8765](http://127.0.0.1:8765/)。口令按下列顺序读取。

1. 进程环境或项目根目录 `.env` 中的 `NSBOT_UI_PASSWORD`，长度为 6–1024 个字符。
2. `data/console-password.txt`。上面没有设置口令，且文件不存在时，首次启动会自动创建它。

修改实际生效的口令后重启服务，旧会话会失效。「记住我」默认保留 30 天，取消勾选后使用浏览器会话 Cookie，最长 12 小时。右上角的「退出登录」只结束当前浏览器的控制台会话，不影响论坛登录。

<p align="center">
  <img src="assets/login.png" width="540" alt="控制台口令登录页，可勾选记住我 30 天">
</p>

### 论坛账号

论坛登录通过浏览器扩展 **Cookie-Editor** 完成：在 Chrome 或 Edge 中登录 NodeSeek，导出 Cookie 后运行 `uv run nsbot import-cookies --browser chrome`（或 `edge`），再用 `uv run nsbot check-login` 复查。完整步骤见 [README 的 Cookie 导入说明](../README.md#用浏览器插件导入-cookie)。

导入时会把本机浏览器 UA 同步到 `data/browser_ua.txt`，后续 HTTP 请求复用同一 UA 以匹配 `cf_clearance`。`browser.channel` 仍用于 HTTP 提交被拦截时的浏览器回退：

| 浏览器回退使用的浏览器 | [config/default.yaml](../config/default.yaml) 中的 `browser.channel` |
| --- | --- |
| Chrome | `chrome`，默认值 |
| Edge | `msedge` |
| Playwright Chromium | `null`，先执行 `uv run playwright install chromium` |

在 Windows 本机已登录论坛，可以按[浏览器插件导入步骤](../README.md#用浏览器插件导入-cookie)复用自己的会话。导入命令默认通过 Windows PowerShell 读取本机剪贴板。

#### 从文件导入 Cookie

在 macOS、Linux 或远程终端里，可以用 `--file` 指定文件。用 Cookie-Editor 在已登录的 NodeSeek 标签页选择「Export → JSON」，把剪贴板内容保存为仓库外、仅自己可读的 UTF-8 纯文本文件。命令读取的是运行 nsbot 的机器上的文件。远程部署时请通过 SSH 等加密连接传输。

以下示例假设文件保存在当前用户的主目录里。

```bash
uv run nsbot import-cookies --file "$HOME/nodeseek-cookies.json"
uv run nsbot check-login
```

确认 `logged_in=True` 且用户名正确后，删除本机和服务器上的临时导出文件，清空剪贴板。请勿把 Cookie 贴到聊天、Issue 或仓库里。遇到站点验证时，先在浏览器里按站点提示完成验证。

## 模型接入

控制台的「设置 → API 与模型」支持配置多个模型服务：

1. 在「模型服务」点击「添加服务商」，填写 **Base URL**（例如 `https://api.example.com/v1`）和对应的 **API Key**。可以添加多个服务，每个服务使用自己的 Key；密钥只保存在本机 `.env`，留空保持原值。
2. 点击「测试并获取模型」，程序会请求 `{Base URL}/models` 获取可用模型列表。勾选需要使用的模型加入下方「候选模型」列表，可以只选一个，也可以选多个。
3. 在「候选模型」中调整顺序：生成回复时按从上到下的顺序依次尝试，失败时自动切换到下一个。模型前显示从域名识别的提供商标签（如 `www.baidu.com` 显示 `baidu`），用于区分重名模型。

接口需兼容 OpenAI Chat Completions（`/chat/completions`）与模型目录（`/models`），并支持 JSON 输出。生成时，帖子内容、选取的评论、风格样本和反馈可能发送给所配置的模型服务。

也可以直接编辑 [config/default.yaml](../config/default.yaml)：

```yaml
llm:
  timeout_seconds: 60
  max_retries_per_provider: 1
  endpoints:
    - id: ep1
      base_url: https://api.example.com/v1
      api_key_env: API_AUTH_TOKEN
  candidates:
    - endpoint_id: ep1
      model: your-model-name
```

密钥放在项目根目录 `.env` 中与 `api_key_env` 同名的变量里，例如 `API_AUTH_TOKEN=...`。`candidates` 的顺序就是调用顺序。手动修改配置文件后重启服务；通过设置页保存的常用选项会同步到当前进程。旧版 `llm.providers` 配置会在加载时自动迁移。

## 风格与反馈

想让草稿更贴近平时说话的习惯，可以先跑一次历史回帖学习。下面三条命令互相独立，按需选用。

```bash
uv run nsbot learn history --pages 5
uv run nsbot learn community --limit 20
uv run nsbot learn stickers
```

它们分别整理自己的回帖、社区公开短评和站内表情目录。生成时会参考这些样本，不会修改模型权重。第三条备选短评另取自[短评词库](../config/quick_replies.yaml)，默认分为 7 组，有 25% 的概率附带一个站内表情。

改过草稿再发送，系统会保留修改前后的文本。选择「不发」时填写的标签和建议，也会作为后续起草的参考。积累一段时间后，可以把常见问题整理成规则。

```bash
uv run nsbot feedback list
uv run nsbot feedback digest
```

第一条命令列出最近的反馈。第二条命令把规则提案保存到 `data/feedback_digest.json`，暂不写入配置。加上 `--no-llm` 可以只用本地规则归纳。

需要长期沿用时，执行 `uv run nsbot feedback digest --apply`。它会重新归纳并写入 [feedback_rules.yaml](../config/feedback_rules.yaml)，结果可能和上次预览有出入。想逐字保留某条建议，可以直接编辑这个文件。

## 命令速查

下表省略了共同的 `uv run nsbot` 前缀。比如 `stats` 的完整命令是 `uv run nsbot stats`。每个子命令后都可以加 `--help`。

| 子命令 | 什么时候用 |
| --- | --- |
| `ui` | 只开控制台，查看数据、调整设置 |
| `run` | 同时启动监测、生成、发布调度和控制台 |
| `run --no-browser` | 启动全部服务，不自动打开浏览器 |
| `run --no-ui` | 只运行后台任务，不提供网页控制台 |
| `doctor` | 检查数据库、浏览器、模型服务、登录态和语料 |
| `init-db` | 单独初始化数据库，平时启动服务时会自动完成 |
| `import-cookies` / `check-login` | 用 Cookie-Editor 导入论坛 Cookie，或检查当前会话 |
| `checkin` / `checkin --status` | 立即执行一次每日签到（默认随机鸡腿；`--fixed` 为固定 5 鸡腿），或只查看今日签到状态 |
| `scan --once --pages 2` | 扫描两页列表并更新观察状态，不生成或发送回复 |
| `draft --post-id 12345` | 对数据库里已有的帖子强制尝试生成草稿，调试时会跳过部分筛选 |
| `stats` | 查看当天用量、观察状态和发布队列 |
| `cleanup` | 立即清理超过保留天数的审核记录、反馈、审计日志和帖子快照（`--days 15` 可临时覆盖天数） |
| `pause` / `resume` | 暂停或恢复监测与生成（已确认的回复继续发布），暂停状态在重启后保留 |

指定配置文件时把选项放在子命令后面，例如 `uv run nsbot run --config config/default.yaml --port 8765`。

## 自动签到

「设置 → 自动签到」中可以开启每日签到，并选择**固定时间**（每天在指定时刻签到）或**随机时间**（每天在设定范围内随机选择一个时刻，同一天内结果稳定）。默认使用随机鸡腿（「试试手气」）；关闭「随机鸡腿签到」则固定获得 5 鸡腿。

自动签到由常驻 `run` 执行：错过设定时间会自动补签，签到失败后按设定间隔重试；签到前会先查询今日状态，已签到不会重复提交。也可以随时运行 `uv run nsbot checkin` 手动签到。

## 数据清理

「设置 → 数据清理」控制数据库的过期数据清理。默认开启，每 6 小时检查一次，保留最近 30 天。

会清理超过保留天数的**已拒绝 / 已跳过 / 已失败 / 已发布**草稿、反馈记录、审计日志、帖子快照和过期控制台会话；待审核与发布队列中的草稿不会被删除。超过「草稿超时提醒」仍未处理的待审核草稿会先标记为已跳过。

常驻 `run` 会按设定间隔自动执行清理（暂停或熔断期间也会继续）。也可以在设置页点击「立即清理过期数据」，或运行 `uv run nsbot cleanup`（加 `--days 15` 可临时覆盖保留天数）。

## 配置与数据

| 文件 | 内容 |
| --- | --- |
| [config/default.yaml](../config/default.yaml) | 运行模式、每日签到、数据清理、触发条件、发布限额、模型顺序和监听地址 |
| [config/interests.yaml](../config/interests.yaml) | 板块、关键词、敏感话题和风险话题 |
| [config/persona.yaml](../config/persona.yaml) | 称呼、语气、用词和篇幅偏好 |
| [config/quick_replies.yaml](../config/quick_replies.yaml) | 本地短语、关键词权重、表情和兜底规则 |
| [config/feedback_rules.yaml](../config/feedback_rules.yaml) | 归纳后生效的反馈规则 |
| [环境变量模板](../config/.env.example) | 控制台口令和模型密钥，复制到项目根目录为 `.env` 后填写 |
| `data/nsbot.db` | 帖子、草稿、发布记录、反馈、风格样本与控制台会话 |
| `data/STOP` | 监测与生成暂停标记（不影响发布队列） |
| `data/logs/`、`data/debug/` | 日志和解析异常时保存的页面，分享前请脱敏 |

论坛会话保存在 `data/storage_state.json`，对应的浏览器信息在 `data/browser_ua.txt`。控制台登录和论坛登录彼此独立，迁移时请妥善保管这两个文件。

## 服务器部署

1. 在有桌面环境的设备上完成论坛登录。迁移前暂停旧实例，检查待发队列。请勿让两个实例同时处理同一账号。
2. 备份 `config/`、`.env` 和 `data/`。运行中备份数据库请使用 SQLite 的备份功能，单独复制 `nsbot.db` 可能遗漏 WAL 中的更改。论坛会话可以迁移，网络环境变化后仍可能需要重新用 Cookie-Editor 导出并导入。
3. 在服务器上执行 `uv sync --frozen --no-dev`。如果使用 Playwright 自带浏览器，将 `browser.channel` 设为 `null`，并安装 Chromium 和对应系统依赖。
4. 先运行 `uv run nsbot check-login`，再用 `uv run nsbot run --no-browser` 启动。确认模型服务和发布队列符合预期后，再恢复运行。

**反向代理。** 保持后端监听 `127.0.0.1:8765`，对外通过 HTTPS 访问。使用 [Nginx 示例](../deploy/nginx-nodeseek.conf) 时替换示例域名，将 `NSBOT_UI_BASE_PATH` 设为 `/nodeseek`，转发时去掉此前缀。仅提供 HTTPS 时可设置 `NSBOT_UI_SECURE_COOKIE=1`。不要把 `.env` 或 `data/` 放进公开静态目录。

**常驻运行。** [systemd 示例](../deploy/nodeseek.service) 使用独立用户 `nsbot`。请按实际环境调整工作目录、Python 路径和读写权限。若不使用[独立论坛代理](../deploy/nodeseek-proxy.service)，从 `After` 和 `Wants` 中去掉 `nodeseek-proxy.service`，无需创建 `data/forum-proxy.txt`。若需要代理，该文件只填本机可访问的代理地址，不填订阅链接。

**容器部署。** [Dockerfile](../deploy/Dockerfile) 是参考配置，在项目根目录执行 `docker build -f deploy/Dockerfile -t nsbot .` 构建（`deploy/Dockerfile.dockerignore` 会自动生效）。容器内将 `ui.host` 设为 `0.0.0.0`，宿主机只向可信代理开放端口。持久化 `/app/data` 和 `/app/config`，通过运行时环境变量注入密钥。若希望网页修改密钥后跨容器重建保留，需另行挂载可写的 `/app/.env`。

## 常见问题

**待审核一直是空的，正常吗？**

先确认启动的是 `run`，再用 `uv run nsbot stats` 看是否处于暂停或熔断状态。观察中的帖子要满足翻页、筛选和延迟条件才会起草。还可以检查当天草稿额度，以及「关键词过滤」里的「必须包含」是否设得太窄。

**已经点了确认，怎么还没发出去？**

先看「发布队列」。刚发过一条、碰到滚动上限或服务熔断，都会让下一条继续等待（「暂停运行」不会阻止发布）。只运行 `ui` 时，可以审核草稿，已确认的回复要等到启动 `run` 后才会发送。遇到登录失效、限流或连续失败，系统可能暂停发布 12–24 小时。先排查原因，别反复提交。

**模型列表正常，为什么生成还是失败？**

先在「设置 → API 与模型」里用「测试并获取模型」确认该服务和密钥可用，再检查基础地址是否重复包含 `/chat/completions`，以及模型能否按要求返回 JSON。运行 `uv run nsbot doctor` 可检查当前配置和连接情况。

**改了口令还是能用旧口令登录？**

先检查进程环境和 `.env` 中是否已经设置 `NSBOT_UI_PASSWORD`，再检查口令文件。修改优先级最高的那一项，重启实际提供网页的服务。

## 开发与测试

代码按职责扁平组织在 `src/nsbot/` 下：[页面解析](../src/nsbot/parsers.py) 与 [站点客户端](../src/nsbot/client.py) 负责抓取和解析，[处理流程](../src/nsbot/pipeline/) 负责筛选、起草和发布，[学习与反馈](../src/nsbot/learn.py) 负责语料整理，[控制台](../src/nsbot/server/) 使用 FastAPI 和原生 JavaScript，[数据层](../src/nsbot/db.py) 使用 SQLAlchemy 和 SQLite。

```bash
uv sync
uv run playwright install chromium
uv run pytest -q
```

欢迎提交 Issue 或 Pull Request。遇到站点改版时，附上脱敏后的页面片段、复现步骤和预期结果会很有帮助。请把对应的回归用例放在 [tests](../tests/) 里，勿提交真实账号、Cookie、密钥或完整调试页面。
