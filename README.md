<p align="center">
  <img src="docs/assets/banner.webp" width="100%" alt="nsbot · NodeSeek 回帖助手，信鸽正在写一张标着 #11 的回帖草稿">
</p>

<p align="center">
  <a href="pyproject.toml"><img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white"></a>
  <a href="src/nsbot/server"><img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&amp;logoColor=white"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/License-MIT-356AE6"></a>
</p>

<p align="center">
  <strong>回帖快一点，语气还是自己的。</strong>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#评论偏好">评论偏好</a> ·
  <a href="docs/guide.md">使用指南</a> ·
  <a href="docs/guide.md#服务器部署">部署</a>
</p>

**nsbot** 是一款可以自己部署的 NodeSeek 快速评论助手。在一个页面里就能看原帖、翻回复、写评论。想随手回一句，可以选常用短评，也可以让 AI 按你的习惯打个草稿。

## 项目特色

- **快速评论**　把常说的几句话存进「短评词库」。点一下备选就能填入回复框，想改几个字也方便。
- **AI 辅助评论**　AI 会读原帖和楼里的回复，给出几种回法，尽量避开别人已经说过的话。
- **AI 评论偏好**　语气、常用词、禁用词、短句占比和表情都可以自己定。审核时留下的建议，AI 下次起草也会参考。
- **帖子筛选**　选出常逛的板块，用关键词过滤不感兴趣的话题。自己发过或已经回过的帖子会自动跳过。
- **发送控制**　默认逐条审核，点「确认发送」才会加入队列。回复间隔和每日上限都可以调整。
- **数据清理**　常驻运行时按保留天数自动清理过期的审核记录、反馈、审计日志和帖子快照；保留策略可在设置页调整，也可以随时手动清理。

![审核控制台演示，左侧是待审核的帖子，右侧是宽带讨论、回复草稿和三条备选](docs/assets/console.png)

## 快速开始

在项目根目录运行下面两条命令。需要 [uv](https://docs.astral.sh/uv/)，项目使用 Python 3.12。前端随服务一起启动，无需单独构建。

```bash
uv sync
uv run nsbot ui
```

打开 [本机控制台](http://127.0.0.1:8765/)。首次启动时，如果没有指定口令，可以在 `data/console-password.txt` 里找到随机生成的口令。

**只想先看看界面，到这里就可以了。** `ui` 不启动后台监测、生成或发布任务。新数据库的待审核列表是空的，上图使用了演示数据。

### 配置模型

在「设置 → API 与模型」里添加一个或多个模型服务，填写 Base URL 和 API Key 后可测试获取可用模型，勾选要使用的模型加入候选列表，并调整候选模型的调用顺序。接口需兼容 OpenAI Chat Completions 与 `/models`，并支持 JSON 输出。[查看配置示例](docs/guide.md#模型接入)

### 用浏览器插件导入 Cookie

在终端按 `Ctrl+C` 停止预览。已经在 Chrome 或 Edge 里登录过论坛，可以直接用浏览器插件导入 Cookie。

下面以 **Windows 本机**为例。浏览器和运行 nsbot 的终端需要在同一台电脑上。

1. 从 [Chrome 应用商店](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm) 或 [Edge 加载项](https://microsoftedge.microsoft.com/addons/detail/cookieeditor/neaplmfkghagebokkhpjpoebhdledlfi) 安装 **Cookie-Editor**。
2. 打开 [NodeSeek](https://www.nodeseek.com/)，确认页面上能看到自己的头像或用户名。保持这个标签页打开。
3. 在项目根目录打开终端，按登录论坛时使用的浏览器粘贴对应命令，**先别按回车**。

   - Chrome 用 `uv run nsbot import-cookies --browser chrome`
   - Edge 用 `uv run nsbot import-cookies --browser edge`

4. 回到 **NodeSeek 标签页**，点浏览器工具栏的「扩展程序」图标，打开 **Cookie-Editor**。如果提示授权，允许它访问当前站点即可。
5. 点击插件底部的 **Export（导出）**，选择 **JSON**。插件会把当前站点的 Cookie 复制到剪贴板。选 **Header String** 也可以。
6. 切回终端，**直接按回车**。命令会读取剪贴板并检查登录状态。看到「登录成功」和自己的用户名后，清空剪贴板。

> [!IMPORTANT]
> Cookie 相当于登录凭证。只导入自己的账号，别把 Cookie 粘贴到终端、聊天或 Issue 里。导出后如果又复制了别的内容，重新执行第 5 步再按回车。

使用 macOS、Linux 或远程终端时，参见[从文件导入 Cookie](docs/guide.md#从文件导入-cookie)。

### 检查登录并启动

```bash
uv run nsbot check-login
```

看到 `logged_in=True`，确认用户名无误后，启动后台任务和控制台。

```bash
uv run nsbot run
```

等到有符合条件的帖子，草稿就会出现在「待审核」里。如果检查未通过，先回到浏览器确认论坛仍处于登录状态，再重新用 Cookie-Editor 导出并导入。更多说明见[登录与浏览器](docs/guide.md#登录与浏览器)。

## 审核草稿

选中帖子，展开「查看回复」就能读到楼里的讨论。拿上图的宽带帖来说，可以直接用「书房插网线能跑多少」，也可以点一下「路由器放哪儿了」换个问法。标有「词库」的短评来自[本地词库](config/quick_replies.yaml)，生成这一条不需要调用模型。

| 想怎么处理 | 在控制台里 |
| --- | --- |
| 这句合适了 | **确认发送**，加入队列。实际发送时间取决于间隔和剩余额度。 |
| 想等楼主再说两句 | **稍后**，暂时收起草稿，随时可以恢复显示。 |
| 对这个话题没兴趣 | **跳过本帖**，以后不再为它起草。 |
| 话题有意思，但这句没说到点上 | **不发**，可以选个原因，或留一句具体的修改建议。 |

如果楼主已经重启过三次，草稿还在劝他重启，选「不发」时可以写一句「先看看楼主试过什么，别重复建议」。下次起草，模型也会读到这条反馈。[把反馈整理成长期规则](docs/guide.md#风格与反馈)

## 评论偏好

在「设置 → 人设与风格」里，用平时说话的方式写几句就够了。

> 像和朋友聊天一样，尽量用短句。遇到求助帖，先问清楚对方试过什么。

如果你从来不说「综上所述」，就把它加到「禁用词」里。想跳过某类帖子，比如抽奖帖，可以到「关键词过滤」里把「抽奖」加进排除关键词。

<table>
  <tr>
    <td width="43%"><a href="docs/assets/preferences.png"><img src="docs/assets/preferences.png" width="100%" alt="人设与风格设置，可以调整说话方式、用词、短句占比和表情"></a></td>
    <td width="57%"><a href="docs/assets/settings.png"><img src="docs/assets/settings.png" width="100%" alt="关键词过滤设置，按用途分组的关键词标签与批量编辑入口"></a></td>
  </tr>
  <tr>
    <td align="center"><sub>设定 AI 的语气和用词</sub></td>
    <td align="center"><sub>关键词可以逐个增删，也可以整批粘贴</sub></td>
  </tr>
</table>

### 为什么默认等到第 11 楼？

有时只想随手回一句，不想让自己的评论出现在帖子首页。nsbot 默认等到帖子已有 **11 条评论**、确认翻到**第二页**后才开始准备草稿。这样发出去的回复通常会排在第二页或更后面，没那么显眼。

想早点参与讨论，可以到「设置 → 帖子监测 → 草稿触发条件」调低「最低评论数」和「最低评论页数」，也可以缩短「触发后随机等待」的时间。

### 发送频率与暂停

默认每天最多发布 20 条。可以在「设置 → 发布与限额」里调整上限和两次回复之间的间隔。想歇一阵，点右上角账号菜单里的「暂停运行」：它只会停止监测与生成，已确认的回复仍会按发布队列继续发送；暂停状态在重启后也会保留。

> [!NOTE]
> 默认模式为 `review`。切换到 `auto` 后，新草稿可以跳过人工审核。请只使用自己的账号并遵守社区规则。自动化操作可能导致限流或封号，请勿用于灌水、广告或骚扰。本项目与 NodeSeek 官方无关。

## 继续阅读

- [工作流程与默认值](docs/guide.md#工作流程与默认值) · 触发条件、筛选、生成和发布间隔
- [命令速查](docs/guide.md#命令速查) · 单次扫描、调试草稿和查看队列
- [配置与数据](docs/guide.md#配置与数据) · 配置文件、控制台口令和备份
- [常见问题](docs/guide.md#常见问题) · 没有草稿、回复未发出、模型或登录异常
- [开发与测试](docs/guide.md#开发与测试) · 代码结构、运行测试和提交问题

[MIT License](LICENSE) · NodeSeek 回帖助手 contributors
