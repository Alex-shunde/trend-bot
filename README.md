# 跨境电商趋势采集（9 个数据源 → 每周 GitHub Actions）

每周一在 GitHub Actions 里自动跑一次，产出三样东西：一份 Excel 报表、一份工作台能直接吃的数据包（关键词 / 资讯 / 榜单 JSON）、以及每个数据源的运行日志。因为跑在境外机房，Etsy、TikTok、Pinterest 这些在国内直连不到的站点，在这里能拿到；结果通过 jsDelivr 分发，你在国内打开工作台就能读。

## 九个数据源，各自能拿到什么

| 数据源 | 拿到什么 | 口径 / 更新频率 | 国内直连 |
| --- | --- | --- | --- |
| **Amazon 榜单** | 6 个类目 × 畅销榜 + 新品榜，每榜前 30 名：标题、价格、评分、评论数、ASIN、链接 | Amazon 页面实时（每次跑都是最新） | ✅ 能 |
| **Exploding Topics** | 正在起量的搜索词：12 个月 / 近 6 个月增长率、美国月搜索量 | 官方接口，按月更新 | ✅ 能 |
| **NRF 假日调查** | 年度假日零售预测（增长 4.2% / 1.013 万亿美元）、感恩节周末人流、礼物品类偏好、消费者信心 | NRF 官网数据页，每年 10-11 月更新 | ✅ 能 |
| **Pinterest Predicts** | 21 条年度趋势 + 官方给出的搜索增长词（如 jelly blush +130%） | 年度报告，一年一变 | ❌ 需 Actions |
| **Etsy 热词** | 美国站月度 Top 20 + 上升最快榜 | eRank 月报（第三方估算，月更） | ✅ 能（走 eRank） |
| **TikTok Shop 美区** | 官方热销榜近 30 天前 19 个商品：销量、评分、店铺、链接 | 官方页面，服务端渲染 | ❌ 需 Actions |
| **TikTok 话题榜** | 热门话题与播放量（备选，可能失败） | Creative Center，需浏览器兜底 | ❌ 需 Actions |
| **Rising Trends** | 按增长排名的美国 Google 搜索需求（Pro API） | 官方 API，月更；需 Key | ✅ 能（要 Key） |
| **跨境资讯** | 雨果网 / 亿邦动力 / AMZ123 / 知无不言 / Amazon 官方卖家公告的最新条目：标题、摘要、日期、原文链接，外加「出口美国相关性」打分 | 五个站点的列表页，每次跑都是最新 | ✅ 能 |

「国内直连」这一列是**实测**：本机网络下 `explodingtopics.com`、`nrf.com`、`help.erank.com`、`amazon.com`、`www.risingtrends.co` 都能直连；`pinterestpredicts.com`、`shop.tiktok.com`、`www.etsy.com` 解析被拦。所以在 GitHub Actions 里跑，不是为了「绕过反爬」，而是因为这些站在部分网络环境里根本到不了。

## 跨境资讯只认五个常用来源

工作台「跨境资讯」页要的是行业新闻，不是「Etsy 第 2 名升到第 1 名」这种榜单摘要。所以 `news_cn` 这一路单独抓五个站点，写进同一个 `latest_news.json`：

| 源 | 抓哪儿 | 关键点 |
| --- | --- | --- |
| 雨果网 | `cifnews.com` 首页头条 / 最新 | 服务端渲染，时间在 `data-cifnews-time` |
| 亿邦动力 | `ebrun.com/label/6` 跨境电商频道 | 首次请求返回一段设 `C3VK` Cookie 的 JS，脚本自动带着重试一次 |
| AMZ123 | `amz123.com/kx` 跨境快讯 | 正文、相对时间、详情链接都在 HTML 里；日期按分组标题（今天 / 昨日）推算。另有「跨境早报」（`a.zb-item`）是一组每日一句话短讯，单独解析、来源标「AMZ123 早报」 |
| 知无不言 | `wearesellers.com` 卖家社区问答流 | 杂项多（招聘、培训、课程、展会），靠下面的相关性打分挡掉 |
| Amazon 卖家公告 | `sell.amazon.com/blog/announcements` | **`sellercentral.amazon.com/news` 要卖家账号登录，匿名抓不到**，所以改抓 Amazon 官方公开的公告页（sitemap 有 lastmod） |

规则：

- 四个中文站 + Amazon 公告，每个源取 `per_source` 条（默认 12），按日期倒序合并，跨源同题去重，导出按 60 条封顶。
- 每条打一个「出口美国相关性」分（`fit_score` / `fit_tags` / `relevant`，权重表在 `trendbot/newscn.py` 的 `FIT_WEIGHTS`）：美国 / 关税 / 清关 / 税务 / 亚马逊平台政策 / 物流费用这类加分；招聘、培训班、专题课、展会门票，以及越南 / 印尼 / 欧元区这种跟中国出口美国无关的地域消息减分。打分是**累加命中数**，不是「每层取一个」，所以「亚马逊 + 账号 + 封号」能到 10 分而不是 3 分。
- 工作台默认不拆页签，一个列表全显示，相关优先排序，不相关的带灰色「相关性低」徽章靠后。
- 分类按标题关键词判：运费 / 关税 / 航运 → 物流关税；亚马逊 / 新规 / 合规 / 侵权 / FBA → 平台政策；其余 → 行业趋势。
- 只要 `news_cn` 有内容，资讯包就**只放媒体资讯**，原来的「榜单衍生资讯」不再混进来；五个源全挂时才退回旧逻辑，保证页面不会突然变空。
- 单源失败不影响其它源，状态与原因写进 `latest_meta.json` 的 `sources`，工作台同步后会显示在数据源那一行。

## 先说清楚它能给你什么、不能给你什么

**能给你**：Etsy 美国站的月度 Top 20 搜索词（真实抓取，已验证可用），每个词比上周升降了几位，哪些词从第 100 名冲进了前 20；TikTok Shop 官方热销榜近 30 天的前 19 个商品，带真实销量、评分、店铺和商品链接；TikTok 热门话题榜（能拿到就拿，拿不到不影响其他部分）；你自选关键词在各榜的命中情况。

**给不了**：Etsy 和 TikTok 都没有公开的「搜索词热度」接口，所以这份报表不是平台官方搜索量数据。Etsy 那一侧读的是 eRank 每月发布的报告，本质是第三方对 Etsy 搜索量的估算，而且是**月更不是周更**——同一个月的四周里，Etsy 的榜单基本不变。

两边给的都是**排名和销量**而不是绝对搜索量。排名变化比绝对数字有用得多，这也是这个脚本每周跑的意义。

## TikTok 有三条路，脚本默认走最稳的那条

**第一条，TikTok Shop 官方排行榜。** `shop.tiktok.com/us/events/ranking-list` 是服务端渲染的普通网页，请求一次就能拿到 19 个商品，商品数据完整地放在页面里的 JSON 中，带 `sold_count`、评分、评价数、店铺名。不需要登录、不需要签名、不需要浏览器。这是目前唯一一条「官方口径 + 能自动化 + 免费」的 TikTok 数据通路，脚本默认走它。

**第二条，Creative Center 热门话题榜。** 这是唯一给出「话题播放量」的地方，但它的接口需要签名，纯请求恒返回 `40101 no permission`，只能靠 Playwright 渲染页面去截获。GitHub Actions 上装了 Chromium 有概率能过，但它只是备选——失败不影响报表其他部分，日志里会写清楚。

**第三条，付费 API。** FastMoss、Kalodata、TikAPI、Apify 都提供接口，最稳最全，但每月几十美元起。如果你以后确实需要话题级数据，这是唯一可靠的自动化方式，别在免费方案上继续耗。

一个实际建议：官方热销榜给的是「某款卖了 234 万件」，比「某话题播放 22 亿次」对选品的指导价值高得多。前者能直接决定你要不要备货、定什么价。所以别太执着于话题榜。

## 五分钟部署

1. 在 GitHub 新建一个仓库。**建议 public**——工作台要直接 pull 仓库里的 JSON，public 才不需要 token；仓库里没有任何密钥（`ETSY_API_KEY` 放在 Actions Secrets，不进代码）。Actions 免费额度每月 2000 分钟，这个任务跑一次约 3–5 分钟。
2. 把本目录全部文件推上去。**不要用网页拖拽上传**——GitHub 的网页上传会静默跳过 `.github` 这种点开头的目录，结果就是 Actions 里什么都看不到。在解压后的 `trend-bot` 目录里打开 PowerShell，把下面几行的 `<你的用户名>` 换成你自己的，逐行执行：

```powershell
git init
git add .
git commit -m "init"
git branch -M main
git remote add origin https://github.com/<你的用户名>/trend-bot.git
git push -u origin main
```

仓库要先在 github.com 上建好（空仓库，不要勾 README），否则 `git push` 会报仓库不存在。

3. 进 Settings → Actions → General，把 Workflow permissions 改成 **Read and write permissions**（不然提交结果那一步会失败）。
4. 打开 Actions 标签页，选 `weekly-trend-crawl`，点 **Run workflow** 手动跑一次。
5. 跑完看 `output/trend_report.xlsx`，以及 Actions 运行页底部 Artifacts 里的 `trend-report`。

## 每周自动跑 / 手动跑

定时是 `.github/workflows/weekly.yml` 里的 `cron: "0 0 * * 1"`，即每周一 UTC 00:00，对应北京时间周一早上 8 点。想换时间就改这一行，注意 cron 用的是 UTC。

手动跑：Actions → `weekly-trend-crawl` → **Run workflow**，可以填两个可选参数：

| 参数 | 作用 |
|---|---|
| `regions` | 只跑指定地区，如 `us` 或 `us,uk`；留空用 `config.yaml` |
| `no_browser` | 勾上则跳过 Chromium 兜底，跑得更快，但拿不到话题榜 |

跑完的结果会自动 commit 回仓库。`output/` 里始终只有最新一份，`data/snapshots/` 里是每周的原始快照，用来算环比。

**数据新鲜度的实话**：TikTok Shop 官方榜是逐日滚动更新的，每周跑一次就是「这一周」的销量榜；Etsy 那一侧依赖 eRank 的月报，eRank 有时会断更（实测 2026-11 的常青页仍是 2026-11-03 那一版），所以 Etsy 的排名一个月内基本不变，别把它的日期当成这周的日期。


## 改你盯的词

打开 `config.yaml`，`watch.keywords` 下面是你要追踪的词。**词要写得宽**——写 `sticker printer` 而不是 `mini sticker printer machine`，后者永远进不了 Top 20，你只会得到一片「未上榜」。

同理，`tiktok.countries` 和 `etsy.regions` 都可以加，但要克制：每多一个地区就多一次请求，越频繁越容易被拦。

## 三个设计取舍，值得你知道

**Etsy 为什么绕道 eRank，而不是直接抓 Etsy。** 实测 `etsy.com/suggestions_ajax.php` 返回 403 加一段 JS 挑战，Etsy 搜索结果页同理。在 GitHub Actions 的微软机房 IP 上基本过不去，写一个必然失败的抓取器没有意义。eRank 的报告页是纯静态 HTML、没有反爬、结构稳定，而且它给的正是「Etsy 美国站 Top 20 搜索词」——恰好是你要的东西。代价是月更。

**TikTok 为什么必须用浏览器。** Creative Center 的接口需要签名字段，纯 requests 请求不管带什么头恒返回 `code 40101 no permission`。实测先访问页面拿 cookie 也没用，因为签名是页面里的 JS 算出来的。所以策略 B 用 Playwright 打开页面、截获页面自己发出的那个 XHR 请求。

**为什么失败三次就放弃。** 重试到成功只会让 IP 进黑名单，下周更惨。三次拿不到就记进日志、继续跑下一项，保证报表其他部分照常产出。

## TikTok 抓不到的时候

这种情况有概率发生：GitHub 的 IP 段被拦、或者 TikTok 改了页面结构。脚本会照常出报表，只是 TikTok 那几页是空的，`运行日志` 里会写明原因。

这时候用人工兜底：把 `data/tiktok_manual.example.csv` 改名成 `data/tiktok_manual.csv`，把你从 FastMoss 后台导出的数据按同样的列贴进去（表头中英文都认，`国家/country`、`话题/hashtag`、`播放量/views`）。下次运行会自动并进报表，日志里标注「CSV 兜底」，不会和自动数据混淆。

## 想更稳的话

`config.yaml` 里把 `etsy.use_open_api` 改成 true，再去 [developers.etsy.com](https://developers.etsy.com/) 免费申请一个 API key，加到仓库 Secrets 里命名 `ETSY_API_KEY`。这样每个关键词还能拿到「Etsy 在售 listing 数」——不是搜索量，但能当竞争强度的代理指标，而且它是官方接口，不受反爬影响。

## 配密钥（都可选，不配也能跑）

到仓库 **Settings → Secrets and variables → Actions → New repository secret**，加两个：

| Secret | 作用 | 不配会怎样 |
| --- | --- | --- |
| `ETSY_API_KEY` | 查 Etsy 在售 listing 数，当竞争强度代理指标 | 跳过这一项，其它照常 |
| `RISINGTRENDS_API_KEY` | 启用 Rising Trends（`rt_live_...`，Pro 才有） | 日志标「跳过」，上升信号由 Amazon 新品榜承担 |

Key 只存在 Secrets 里，不进代码、不进仓库、不会出现在 Actions 日志里（脚本没有打印它）。**任何时候都不需要账号密码**——这里要的是可随时吊销的 Key。

## 消费者需求雷达：给其他 Skill 的固定数据出口

新增的消费者需求模块不会覆盖原来的 `output/workbench/latest_keywords.json`，避免改变旧 Skill 正在使用的数据口径。它单独发布以下固定文件：

| 文件 | 用途 |
| --- | --- |
| `output/workbench/latest_consumer_keywords.json` | 经人工/AI复核后填写的消费者需求候选关键词，字段兼容原关键词对象结构 |
| `output/consumer/latest_consumer_content.json` | 原始公开内容证据，含平台、链接、原文和信号预标记 |
| `output/consumer/weekly_opportunity_prompt.md` | 每周 JTBD / 痛点聚类分析提示词 |

合并到 `main` 后，其他 Skill 可通过以下固定地址读取消费者关键词：

`https://cdn.jsdelivr.net/gh/Alex-shunde/trend-bot@main/output/workbench/latest_consumer_keywords.json`

注意：`candidate_keywords` 必须在 `data/consumer_inbox.csv` 中经过人工/AI复核后填写，多个词用分号分隔。系统不会把原始评论里的任意词语自动伪装成已验证关键词。原来的 `latest_keywords.json` 路径、字段和内容保持不变。

## 国内 IP 怎么读到这些数据

这是整套方案存在的理由，所以说清楚链路：

```
GitHub Actions（境外机房）→ 抓 9 个源 → 提交 output/workbench/*.json 回仓库
        ↓
工作台（本地双击打开，file:// 也能跑）→ 按顺序试这几条路
        ① GitHub 接口 api.github.com（实时，无缓存）← 填了 Token 就走这条
        ② 匿名 GitHub 接口（60 次/时，一次同步花 4 次）
        ③ jsDelivr 镜像 testingcf → fastly → cdn（有 CDN 缓存）
        ④ raw.githubusercontent.com（国内多半不通，纯兜底）
```

- **不用代理、不用 VPN。** 本机实测：`api.github.com`、`testingcf.jsdelivr.net`、`fastly.jsdelivr.net` 直连都通；`cdn.jsdelivr.net` 和 `raw.githubusercontent.com` 连不上（所以它们排在后面）。
- **为什么要有 Token**：匿名接口 60 次/小时是**按 IP** 算的，机房/公司出口很容易被别人占满——实测直接返回 `403 API rate limit exceeded`。填一个 Token 后是 5000 次/小时，基本不会撞上。
- **镜像有缓存，别把它当主源**：jsDelivr 对 `@main` 分支引用有最长 12 小时缓存，实测调 `purge.jsdelivr.net` 也清不干净（返回 finished，内容还是旧的）。所以工作台把 GitHub 接口放第一位，镜像只做兜底。workflow 里仍然会请求一次 purge，算多一层尝试。
- **拿不到就明说。** 某个源失败时，`latest_meta.json` 里会写 `status=失败` 和原因，工作台上会显示「X 源 失败」，不会用旧数据冒充新数据（Pinterest 例外：它会明确标注「用的是 2026-11-28 快照」）。
- **想手动刷新**：Actions 页 → `weekly-trend-crawl` → Run workflow，可选只跑某几个源（`only` 参数）。工作台的「立即同步」只负责**读**仓库，不会触发 Actions（浏览器拿不到你的 PAT 写权限）。
- **只改了文档也会触发一次采集**，为了不浪费额度，workflow 的 `paths-ignore` 里列了 `output/**` 和 `**.md`：只改 README 的提交不会跑采集。

## 接进你的工作台

工作台是离线单文件 HTML，但它**能联网 fetch**，所以不需要本地定时任务：直接在设置里填仓库名，工作台打开时自己去拉。

每次跑完，仓库里会多出这些文件，字段和工作台里的 `TREND_KEYWORDS` / `TREND_NEWS` 完全一致：

```
output/workbench/latest_keywords.json   # [{keyword, source, site, type, competition, note}, ...]
output/workbench/latest_news.json       # {"items":[{title, source, date, category, summary, link, importance, verified}, ...]}
output/workbench/latest_meta.json       # 这次跑得怎么样：生成时间、各源状态、条数
output/workbench/keywords_YYYYMMDD.json # 按日归档，方便回溯
output/workbench/news_YYYYMMDD.json
```

**接法（已内置在 `工作台.html` 里）**：

1. 工作台 → 设置 → 「趋势数据 · GitHub 自动同步」→ 填 `你的用户名/trend-bot`。
2. 下面那个 Token 框，粘一个**只读** fine-grained PAT（GitHub → Settings → Developer settings → Fine-grained tokens → 只勾这个仓库的 **Contents: Read-only**）。填了走 5000 次/小时，不填走匿名 60 次/小时。
3. 保存 → 点「立即同步」；或者下次打开工作台时自动同步（每天最多一次）。
4. 关键词并入「关键词」，资讯并入「跨境资讯」，榜单进「实时榜单」，**按关键词 / 标题去重，只增不删**，重复同步不会产生重复行。

拉取按顺序试，前一条不通就换下一条：

```
https://api.github.com/repos/<用户>/<仓库>/contents/output/workbench/     ← 实时，无缓存（首选）
https://testingcf.jsdelivr.net/gh/<用户>/<仓库>@main/output/workbench/    ← 国内直连，但有 12h 缓存
https://fastly.jsdelivr.net/gh/<用户>/<仓库>@main/output/workbench/
https://cdn.jsdelivr.net/gh/<用户>/<仓库>@main/output/workbench/          ← 本机实测不通
https://raw.githubusercontent.com/<用户>/<仓库>/main/output/workbench/    ← 兜底
```

也可以把仓库地址填成 `https://github.com/你的用户名/trend-bot`，工作台会自动归一化；填其它完整 URL 则直接当数据源根目录用（自建反代、内网镜像都行）。

**关于仓库公开还是私有：** 工作台要自动拉 JSON，仓库设成 **public** 最省事（只能用 public 的匿名接口；私有仓库的接口必须带 Token）。仓库里没有任何密钥——`ETSY_API_KEY` 存在 Actions 的 Secrets 里，不会进代码，也不会出现在仓库文件中。

**CDN 缓存的实话**：jsDelivr 对 `@main` 有最长 12 小时缓存，实测 `purge.jsdelivr.net` 也清不干净（返回 finished 但内容还是旧的）。所以「数据生成时间」以工作台状态条上那个 `generated_at` 为准——如果显示的是上周的，说明走的是镜像旧缓存，点「立即同步」重试，或者把 Token 填上换实时接口。

## 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 同步提示成功，但「数据生成」还是上周的日期，关键词新增 0 | 那周 Actions 其实失败了：旧版「离线自测」是硬门禁，里面一条写死日期的断言过了 fixture 那天就必红，于是「采集」被跳过，仓库里一直是旧 JSON | 打开 Actions 看哪一步是红叉。自 2026-12-07 起「离线自测」改成 `continue-on-error`，测试红只提醒不拦采集；工作台状态条超过 7.2 天也会变红并给 Actions 直达链接 |
| 官方榜报「页面里没有 `__MODERN_ROUTER_DATA__`」，页面上千字节而不是 90 万 | 换了 UA，被站点降级返回空壳页（HTTP 200 但没数据） | `net.py` 的 `UA_POOL` 里只留验过的 Windows UA；换 UA 前先在那个站上实测一遍 |
| 运行日志里 Etsy 显示「所有候选 URL 均未命中」 | eRank 改了文章 URL 规则 | 打开 help.erank.com/blog/ 找到最新一篇，把 slug 加进 `etsy.py` 的 `EVERGREEN`（常青页优先，它会自动指向最新一期） |
| 工作台点「立即同步」报 404 | 仓库还没跑过 Action，`output/workbench/` 不存在；或分支不是 `main` | 先手动 Run workflow 一次；分支不是 main 就改 `工作台.html` 里 `TREND_CDN_HOSTS` 的 `@main` |
| 工作台点同步一直超时 | jsDelivr 在你当前网络被拦 | 把仓库地址改成自建反代 URL，或改用「导入关键词包 / 资讯包」JSON 文件 |
| 官方榜偶尔报错但重跑就好 | 站点偶发返回不完整页面 | 脚本已内置「换 UA 重试一次」，若连续两周都失败再查 |
| TikTok 一直是 `40101 no permission` 且浏览器兜底也失败 | IP 被拦或页面改版 | 官方榜不受影响；话题榜可改用人工兜底 CSV，长期方案是接付费 API |
| Action 报 `Permission denied` 在 push 那步 | 没开写权限 | Settings → Actions → General → Read and write permissions |
| 报表里 Etsy 排名全是「新上榜」 | 历史快照为空，第一次跑的正常表现 | 跑两周就正常了 |

## 合规与风险

脚本只读公开页面，请求之间随机停顿 1–3 秒，不并发、不绕验证码。eRank 的文章内容版权归 eRank，抓下来自己看没问题，别二次分发。TikTok Creative Center 的内部接口没有公开授权，个人选品研究属于常见用法，但如果你要把它做成对外产品或者提高抓取频率，应该走官方的 Ads API 或买 FastMoss / Kalodata 这类授权数据。

## 文件结构

```
trend-bot/
├── run.py                    主入口（全量：关键词 / 资讯 / 榜单）
├── refresh_news.py           只刷资讯，不动关键词和榜单（调资讯源后单独验用）
├── config.yaml               国家、地区、盯的词、资讯源与每条条数
├── trendbot/
│   ├── net.py                HTTP 重试与限速（默认不信系统代理）
│   ├── amazon.py             畅销榜 + 新品榜（6 类目 × 2）
│   ├── exploding.py          Exploding Topics 起量词（类目可配）
│   ├── nrf.py                NRF 冬季假日数据
│   ├── pinterest.py          Pinterest Predicts（实时 + 快照兜底）
│   ├── rising.py             Rising Trends 官方 API（需 Key）
│   ├── etsy.py               eRank 报告解析 + Etsy Open API
│   ├── tiktokshop.py         TikTok Shop 官方榜（首选，SSR JSON）
│   ├── tiktok.py             Creative Center 话题榜 + 浏览器兜底 + CSV 兜底
│   ├── newscn.py             五个跨境资讯源解析 + 出口美国相关性打分
│   ├── report.py             快照对比、Excel/CSV 生成
│   └── workbench.py          导出工作台能直接吃的 JSON 包
├── data/
│   ├── pinterest_predicts_2026.json   Pinterest 年度报告静态快照（21 条）
│   └── tiktok_manual.example.csv
├── tests/test_offline.py     不联网跑通全流程
└── .github/workflows/weekly.yml
```

改完代码先跑 `python tests/test_offline.py`，断言全过再提交，能挡住大部分手误。

**一条硬规矩**：测试里的日期断言必须相对「运行当天」算，绝不能写死某一天。2026-12-01 起连续两周没采到关键词，就是因为 fixture 是 11-30 抓的、断言却是 `== 今天`，过了那天每次跑必红，而旧版 workflow 把「离线自测」当硬门禁，直接跳过「采集」——数据在仓库里一动不动，页面却显示「同步成功」。
