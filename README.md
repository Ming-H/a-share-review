# a-share-review · A股日频复盘哨兵

盯持仓与观察池的**日频监控系统**（v3.x 连续复盘系统），每日产出三板块复盘——

1. **大盘**：指数量能 / 资金主线 / 情绪梯队 / 财报高增 / 行业高频指标
2. **关注标的全息卡**：行情三线 / 资金摘要 / 解禁 / 研报 / 公告解读（巨潮新公告分级 + 互动易问答）
3. **回检**：昨日观察今日验证，附量价图表与时间序列

发布为飞书文档《YYYY年M月D日A股复盘》连续归档。数据源：东方财富 + 腾讯/新浪 + 问财 + 华尔街见闻 + 巨潮。

详见 `SKILL.md`。


---

## invest 技能家族

本技能是个人投资研究技能族 **invest** 的成员（本地 monorepo 开发、按单品仓发布，全族数据流：发现→跟踪→决策）。

| 仓库 | 角色 | 说明 |
|---|---|---|
| [earnings-reader](https://github.com/Ming-H/earnings-reader) | 季频任务·财报筛选 | 财报披露期对指定日期跑确定性流程：40%三线闸门→近4季三线明细→飞书监测日报+台账，无模型判定 |
| [本仓](https://github.com/Ming-H/a-share-review) | 日频哨兵·盯盘复盘 | 大盘三板块复盘/关注标的全息卡/公告雷达解读+昨日观察回检，产飞书复盘文档 |
| [tenscreener](https://github.com/Ming-H/tenscreener) | 判定引擎·十倍股分级 | 单标的五问漏斗判定（时代β/行业β/个股α/发现度/风险）+ watch/track 跟踪，Stage1 三线40%硬闸 |
| [jingshui](https://github.com/Ming-H/jingshui) | 方法论·总典 | 静水2008 投资体系：选股方法论/六段式财报分析/选股执行SOP |
| [can-slim](https://github.com/Ming-H/can-slim) | 方法论·体检典 | 欧奈尔《笑傲股市》CAN SLIM 七要素清单 |
| [lynch](https://github.com/Ming-H/lynch) | 方法论·透镜典 | 彼得·林奇六分类/估值尺/避雷清单 |
| [cninfo-disclosure](https://github.com/Ming-H/cninfo-disclosure) | 数据底座 | 巨潮财报/招股书 + 港交所 + 东财券商研报 PDF 供给 |

**安装**（Claude Code 只认平铺一层 `skills/<名>/SKILL.md`）：

```bash
# 用户级
git clone https://github.com/Ming-H/a-share-review.git ~/.claude/skills/a-share-review/
# 或项目级
git clone https://github.com/Ming-H/a-share-review.git <你的项目>/.claude/skills/a-share-review/
```

> 仅供学习研究，不构成投资建议。
