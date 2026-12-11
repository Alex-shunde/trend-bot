# Consumer Demand Radar V1 — 零付费试运行

## 目标
在现有 trend-bot 上增加消费者需求证据入口，不替换 Amazon / Etsy / TikTok / Pinterest 趋势模块。V1 不调用平台 API、不使用 Apify、不自动绕过登录或验证码。

## 每周操作
1. 从 TikTok Creative Center、Reddit、YouTube、Pinterest 的公开页面发现内容。
2. 优先挑选包含具体使用场景、抱怨、求助、替代方案或购买意图的内容。
3. 每条帖子或评论一行，填入 \`data/consumer_inbox.csv\`。复制 \`data/consumer_inbox.example.csv\` 后改名即可。
4. 将 CSV 提交到 GitHub 仓库。每周 workflow 会生成 CSV、JSON、运行摘要和 AI 分析提示词，并发布固定地址 `output/workbench/latest_consumer_keywords.json` 供其他 Skill 读取。\n\n原有 `latest_keywords.json` 保持原结构和原数据口径，不混入未经验证的消费者词。消费者候选词单独发布，只有在 CSV 的 `candidate_keywords` 列明确填写后才会进入关键词 feed。
5. 打开 \`output/consumer/weekly_opportunity_prompt.md\`，将提示词和证据交给 ChatGPT 做 JTBD 聚类和机会分析。

## 字段
- \`platform\`: reddit / tiktok / youtube / pinterest
- \`category\`: Home Organization / Home Decor / Gift 等
- \`content_type\`: post / comment / video
- \`title\`: 帖子或视频标题
- \`url\`: 原始公开链接
- \`published_at\`: 内容发布时间
- \`raw_text\`: 公开正文、字幕摘录或评论原文
- \`views\` / \`likes\`: 可获取时填写，没有就留空
- \`collected_at\`: 实际收集日期

## 当前边界
- 规则预标记只提示可能出现的痛点、明确需求、购买意图或替代方案，不等于 AI 判断或需求评分。
- V1 不自动抓取评论、不声称覆盖全平台；每个机会结论必须回溯到原始链接和原文。
- 不要收集私信、私人群组内容、账号密码或非公开个人信息。
- 建议每周先收集 30–50 条，重点验证 Home Organization、Home Decor、Gift 三类。
