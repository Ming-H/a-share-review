#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review.py — a-share-review 编排入口 v2 (手动运行, 本机)。

v2 变更(2026-11-02 设计升级: 从"日报快照"到"连续复盘系统"):
- 时间序列: outputs/machine.jsonl 每日 append 全模块结构化快照
  → 板块资金流连续性标注(第N日流入/流出)、量能趋势、watchlist 触发位收敛追踪
- 昨日观察回检: 解析昨日 review.md 的"明日观察" + 昨日 machine 快照,
  机检项(触发位/MA5)自动判定, 生成 ⟦CLAUDE⟧ 回检段 —— 判断积累信用
- watchlist 分组双卡: 带 cost = holding 卡(距成本/E1三线预警/回撤裁定)
  无 cost = watching 卡(触发位收敛%/R2新高进度/披露倒计时)
- 事件区: 解禁日历(东财, 免费) + 下期预约披露日(东财, 免费)
- 财报三线: 问财 1 次批量(额度预算 3-5 → 4-6 次/日)
- 判断素材包: outputs/{date}/notes_for_claude.md (昨日资金 diff/连板对比/量能/回检),
  Claude 润色前必读, 内容不进正稿
- 降级可见性: manifest.json 记录 degraded 清单, 草稿尾部自动列"本次数据降级项"
- 两市成交口径: 上证+深证综指(旧版五指数加总重复计算); M判定分层 MA5/20 + MA250年线β

用法:
  python3 review.py                          # 全自动: 取数→图表→markdown→飞书发布
  python3 review.py --no-publish             # 只产出 outputs/{date}/review.md + 图表(Claude润色后再发)
  python3 review.py --publish                # 发布已存在的 outputs/{date}/review.md
  python3 review.py --set 600519:1500.00,300750:250.00   # holding(带成本,示例)
  python3 review.py --add 300750             # watching(无成本) 追加
  python3 review.py --remove 600519 --list --clear

隐私: watchlist.json 与 outputs/ 均在 .gitignore 中, 永不进仓库。
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import data  # noqa: E402
import charts  # noqa: E402
import profile  # noqa: E402  (v3.2 买方画像: 大单结构+席位打标)

WATCHLIST = os.path.join(ROOT, "watchlist.json")
OUTROOT = os.path.join(ROOT, "outputs")
FEISHU_CACHE = os.path.join(OUTROOT, "feishu_folder.json")
MACHINE = os.path.join(OUTROOT, "machine.jsonl")   # 时间序列: 一日一行
FOLDER_NAME = "A股复盘"
PASS_LINE = 40.0  # 静水增速线(E1预警用)


# ---------------- watchlist ----------------

# ---------------- 模块四B: 公告雷达(重点标的, 2026-11-05 移植自 h1-monitor watch_radar) ----------------

# 程序性公告: 只列出不解读(标题党噪音, watch_radar 实测经验)
ANN_ROUTINE = ("董事会决议", "监事会", "股东大会", "年度报告", "季度报告", "半年度报告",
               "摘要", "更正", "补充公告", "独立董事", "审计委员会", "召开", "投票",
               "网上说明会", "公司章程", "取消", "延期", "募集资金存放",
               "专项意见", "中介机构", "持续督导")
# 关键公告: 下载 PDF 供 Claude 解读
ANN_KEY = ("业绩预告", "业绩快报", "预增", "预减", "预亏", "扭亏", "重大合同", "中标",
           "回购", "增持", "减持", "质押", "解除质押", "停牌", "复牌", "立案", "问询",
           "监管", "警示", "辞职", "离职", "聘任", "定增", "向特定对象发行", "配股",
           "可转债", "分红", "派息", "股权激励", "收购", "出售", "转让", "投资协议",
           "战略合作", "重大事项", "停产", "事故", "诉讼", "仲裁", "冻结", "业绩修正",
           # v3.6 通用渠道扩展: 调研纪要与说明会从"程序性"升级为关键公告(下PDF解读)
           "投资者关系活动记录", "业绩说明会", "路演",
           # v4.2: 证券简称变更/工商变更升级为关键(重组里程碑)
           "证券简称变更", "完成工商变更")
ANN_PDF_CAP = 6   # 单日最多下 PDF 解读的公告数(防素材包爆炸)


def announcement_radar(stocks, outdir, days=2):
    """重点标的公告雷达: 昨今(days=2)新公告 -> 关键词分级(关键下PDF/程序性只列) ->
    渲染 ⟦CLAUDE⟧ 解读占位 + PDF 文本落 ann_texts.md(素材包, 不进正稿)。
    seen 按 pdf_url 跨日去重(outputs/ann_seen.json), 同一公告只解读一次。
    -> (section_lines, 新公告数, 带PDF数)。"""
    # v3.5: seen 落盘改为"发布时合并"(outdir/ann_pending.json), 草稿运行不再永久烧掉公告;
    # 同日本目录 pending 也计入已见(幂等), 全局账本只在 publish 成功后更新
    seen_fp = os.path.join(OUTROOT, "ann_seen.json")
    pend_fp = os.path.join(outdir, "ann_pending.json")
    seen = {}
    for fp in (seen_fp, pend_fp):
        if os.path.exists(fp):
            try:
                seen.update(json.load(open(fp, encoding="utf-8")))
            except Exception:
                pass
    L = ["### 2.4 公告解读（关注标的 %d 只 · 巨潮）" % len(stocks),
         "> 窗口: 近%d日新公告 | 关键公告带解读, 程序性只列 | 同一公告跨日只解读一次" % days, ""]
    texts, n_new, n_pdf = [], 0, 0
    for s in stocks:
        code = str(s.get("code")).split(".")[0]
        name = s.get("name") or code
        try:
            anns = data.announcements_recent(code, days=days, limit=15)
        except Exception:
            anns = []
        new = [a for a in anns if a.get("pdf_url") and a["pdf_url"] not in seen]
        for a in new:
            seen[a["pdf_url"]] = {"stock": code, "date": a["date"], "title": a["title"][:60]}
        if not new:
            continue
        n_new += len(new)
        cost = s.get("cost")
        L.append("- **%s(%s)**（%s, %d 条新公告）：" % (name, code, "持仓" if cost else "观察", len(new)))
        _today = datetime.date.today().isoformat()

        def _dtxt(a):
            # v3.5.1: 巨潮晚间披露标记次日 → 显式标"⚑明日", 当晚即纳入解读
            return "%s⚑明日" % a["date"][5:] if a.get("date", "") > _today else a["date"][5:]

        for a in new:
            # 判定: 命中关键关键词 -> 解读(标题同时含 摘要/更正/补充 的降级为程序性); 其余只列
            is_key = any(k in a["title"] for k in ANN_KEY) and not any(
                r in a["title"] for r in ("摘要", "更正", "补充"))
            if is_key and n_pdf < ANN_PDF_CAP:
                txt = data.ann_pdf_text(a["pdf_url"])
                if txt:
                    n_pdf += 1
                    texts.append("## %s(%s)《%s》(%s)\n%s" % (name, code, a["title"], a["date"], txt))
                    L.append("  - 《%s》(%s) ⟦CLAUDE: 公告解读——读同目录 ann_texts.md 对应段, "
                             "结合该股(%s%s), 3行内答: ①说了什么(数字/条款) ②改变了什么(结合该股状态) "
                             "③该盯什么; 无实质信息就一句话带过⟧"
                             % (a["title"][:44], _dtxt(a), "持仓成本%s" % cost if cost else "观察组",
                                (" 触发位" + str(s.get("trig"))) if s.get("trig") else ""))
                else:
                    L.append("  - 《%s》(%s) ⚠PDF下载失败(链接见巨潮)" % (a["title"][:44], _dtxt(a)))
            else:
                L.append("  - 《%s》(%s) — 程序性" % (a["title"][:44], _dtxt(a)))
        L.append("")
    if n_new == 0:
        L.append("近%d日重点标的无新公告。" % days)
        L.append("")
    # 素材落盘(不进正稿) + seen 台账
    if texts:
        open(os.path.join(outdir, "ann_texts.md"), "w", encoding="utf-8").write(
            "# 公告原文素材(解读用, 不进正稿)\n\n" + "\n\n---\n\n".join(texts) + "\n")
    try:
        json.dump(seen, open(pend_fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass
    return L, n_new, n_pdf


def load_watchlist():
    if os.path.exists(WATCHLIST):
        try:
            return json.load(open(WATCHLIST)).get("stocks", [])
        except Exception:
            return []
    return []


def save_watchlist(stocks):
    os.makedirs(OUTROOT, exist_ok=True)
    json.dump({"stocks": stocks}, open(WATCHLIST, "w"), ensure_ascii=False, indent=1)


def parse_entry(tok):
    if ":" in tok:
        c, cost = tok.split(":", 1)
        try:
            return {"code": c.strip(), "cost": float(cost)}
        except ValueError:
            return {"code": tok.strip()}
    return {"code": tok.strip()}


def watchlist_ops(args):
    stocks = load_watchlist()
    changed = False
    if args.clear:
        stocks, changed = [], True
    if args.set:
        stocks = []
        for tok in args.set.split(","):
            tok = tok.strip()
            if tok:
                stocks.append(parse_entry(tok))
        changed = True
    for tok in args.add or []:
        e = parse_entry(tok)
        if not any(s["code"] == e["code"] for s in stocks):
            stocks.append(e)
        changed = True
    for c in args.remove or []:
        stocks = [s for s in stocks if s["code"] != c]
        changed = True
    if changed:
        q = data.stock_quotes_batch([s["code"] for s in stocks])
        for s in stocks:
            s.setdefault("name", (q.get(s["code"]) or {}).get("name") or s["code"])
        save_watchlist(stocks)
    return stocks, changed


# ---------------- 时间序列(昨日快照) ----------------

def load_machine(n=10):
    """读最近 n 日机器快照(旧→新)。损坏行跳过。"""
    out = []
    if not os.path.exists(MACHINE):
        return out
    for line in open(MACHINE):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out[-n:]


def prev_day(days_list):
    return days_list[-2] if len(days_list) >= 2 else None


def flow_streak(hist, name, sign):
    """板块资金流连续性: 从最近一日往前数 name 连续 sign(净入/净出) 的天数。"""
    n = 0
    for day in reversed(hist):
        names = set()
        for r in (day.get("flows") or {}).get("inflow" if sign > 0 else "outflow") or []:
            names.add(r.get("name"))
        if name in names:
            n += 1
        else:
            break
    return n


def parse_yesterday_watch(prev_dir):
    """解析昨日 review.md 的「明日观察」行(自由文本, 供回检与素材包)。"""
    md = os.path.join(prev_dir, "review.md")
    if not os.path.exists(md):
        return None
    for line in open(md):
        if "明日观察" in line and "⟦" not in line:
            return line.split("明日观察：", 1)[-1].strip()
    return None


# ---------------- 数据与渲染 ----------------

def cn_date(iso):
    y, m, d = iso.split("-")
    return "%d年%d月%d日" % (int(y), int(m), int(d))


def fmt(x, f="%.2f", na="—"):
    return (f % x) if isinstance(x, (int, float)) else na


def build(args):
    degraded = []
    hist = load_machine(10)

    # 交易日 = --date 参数优先; 否则上证K线最后一根(三级降级; 全失败用自然日)
    sh_rows = data.index_closes("sh000001", 300)
    if getattr(args, "date", None):
        trade_date = args.date
        # 截取到指定日的K线(模拟"当天收盘后"视角)
        sh_rows = [r for r in sh_rows if r["date"] <= trade_date]
    else:
        trade_date = sh_rows[-1]["date"] if sh_rows else datetime.date.today().isoformat()
    prev = next((d for d in reversed(hist) if d.get("date") != trade_date), None)
    outdir = os.path.join(OUTROOT, trade_date)
    os.makedirs(outdir, exist_ok=True)
    import glob as _glob
    for _old in _glob.glob(os.path.join(outdir, "chart*.png")):
        os.remove(_old)
    lines, imgs = [], []
    fig_no = 0          # v3: 全局自增图号(图缺失跳号, 防锚点碰撞)

    # ===== 模块一 市场总览 =====
    try:
        ov = data.index_overview()
    except Exception:
        ov = [{"name": n, "close": None, "chg": None, "amount_yi": None} for _, n in data.INDICES]
        degraded.append("指数总览")
    br = data.breadth_today()
    if not br:
        degraded.append("涨跌家数")
    msh = data.ma_status(sh_rows) if len(sh_rows) >= 20 else None
    if not msh:
        degraded.append("M判定")
    mcyb = data.ma_status(data.index_closes("sz399006", 300))

    amt_series = data.market_total_amount(10)
    total_amt = amt_series[-1]["amount_yi"] if amt_series else None
    amt_fallback = None
    if total_amt is None and ov:
        # 快照后备: 腾讯实时(上证+深成指, 口径略窄于深综, 好过没有)
        d = {x["name"]: x.get("amount_yi") for x in ov}
        if d.get("上证指数") and d.get("深证成指"):
            amt_fallback = round(d["上证指数"] + d["深证成指"], 0)
            total_amt = amt_fallback
    amt5 = (sum(x["amount_yi"] for x in amt_series[-6:-1]) / 5) if len(amt_series) >= 6 else None
    prev_amt = amt_series[-2]["amount_yi"] if len(amt_series) >= 2 else None
    amt_delta = round(total_amt - prev_amt) if (total_amt and prev_amt) else None
    amt_state = ("放量" if (total_amt and amt5 and total_amt > amt5 * 1.05)
                 else "缩量" if (total_amt and amt5 and total_amt < amt5 * 0.95) else "常量")
    if amt_series:
        amt_series[-1]["amount_state"] = amt_state

    lines += ["## 第一部分 · 隔夜国际市场与A股大盘", ""]
    # ===== 1.0 隔夜全球市场(v3.7 晨跑模式: 美股收盘×持仓β) =====
    og = data.overnight_global()
    if og:
        lines += ["### 1.0 隔夜全球市场（美股最近收盘 × 持仓β）", "",
                  "| 指标 | 收盘 | 涨跌 | β映射 |",
                  "|---|---:|---:|---|"]
        for x in og:
            chg = ("%+.2f%%" % x["chg_pct"]) if x.get("chg_pct") is not None else "—"
            lines.append("| %s | %s | %s | %s |" % (x["label"], x["price"], chg, x["beta"]))
        lines += ["", "⟦CLAUDE: 隔夜美股(A股收盘后)对今日开盘的含义——先用1句概括昨日A股自身走势(不归因美股), 再看上表(道指/纳指/XBI/油价/汇率), 2-3句: ①昨日A股为什么这样走 ②隔夜美股确认/背离了什么 ③对今日开盘顺风/逆风/中性 + 最该注意的一件事⟧", ""]
    else:
        degraded.append("隔夜全球市场")
    lines += ["### 1.1 指数与量能", "",
              "| 指数 | 收盘 | 涨跌幅 |",
              "|---|---:|---:|"]
    # --date模式: 指数从K线取(实时接口不支持历史)
    if getattr(args, "date", None) and sh_rows:
        prev_sh = [r for r in sh_rows if r["date"] < trade_date]
        prev_close = prev_sh[-1]["close"] if prev_sh else None
        cur_close = sh_rows[-1]["close"] if sh_rows else None
        chg = round((cur_close/prev_close-1)*100, 2) if prev_close else None
        lines.append("| 上证指数 | %s | %s |" % (fmt(cur_close), ("%+.2f%%"%chg) if chg is not None else "—"))
        lines.append("| (其余指数为实时口径,--date模式暂不支持) | — | — |")
    else:
        for x in ov:
            lines.append("| %s | %s | %s |" % (
                x["name"], fmt(x["close"]), ("%+.2f%%" % x["chg"]) if x["chg"] is not None else "—"))
    if getattr(args, "date", None) and br:
        br_txt = "涨跌家数(实时口径,非%s): 涨%d/跌%d" % (trade_date, br["up"], br["down"])
    else:
        br_txt = ("涨%d家 / 跌%d家 / 平%d家" % (br["up"], br["down"], br["flat"])) if br else "未获取"
    ma5_s = (msh or {}).get("ma5"); ma20_s = (msh or {}).get("ma20")
    close_s = ov[0]["close"] if ov else None
    if msh and close_s and ma5_s and ma20_s:
        ma_align = "多头排列" if ma5_s > ma20_s else "空头排列"
        px_pos = ("现价>MA5" if close_s > ma5_s else
                  "现价踩MA20⚠" if abs(close_s - ma20_s) / ma20_s < 0.003 else
                  "现价<MA5⚠")
        m_txt = "M短线: %s·%s(MA5 %s | MA20 %s | 收%s)" % (ma_align, px_pos, ma5_s, ma20_s, close_s)
    else:
        m_txt = "M判定未获取"
    if (msh or {}).get("ma250"):
        m_txt += " | 年线β: %s(收盘%s vs MA250 %s)" % (
            "on" if msh.get("beta") == "on" else "off", fmt(sh_rows[-1]["close"], "%.0f"), msh["ma250"])
    amt_txt = ("**两市成交 %s 亿**" % "{:,.0f}".format(total_amt)) if total_amt else "两市成交未获取"
    if amt_fallback:
        amt_txt += "(快照口径:上证+深成指)"
    if amt_delta is not None:
        amt_txt += "（较昨日%+d亿）" % amt_delta
    if amt5:
        pct5 = round((total_amt / amt5 - 1) * 100, 1) if amt5 else 0
        amt_txt += "，{}5日均({:,.0f}亿,偏差{:+.1f}%)".format(amt_state, round(amt5), pct5)
    lines += ["", amt_txt + " | " + br_txt + " | " + m_txt, ""]
    if len(amt_series) >= 5 and sh_rows:
        n = min(len(amt_series), 10)
        dates = [x["date"][5:] for x in amt_series[-n:]]
        close_map = {r["date"]: r["close"] for r in sh_rows}
        closes = [close_map.get(x["date"]) for x in amt_series[-n:]]
        try:
            p = charts.chart_volume(dates, [x["amount_yi"] for x in amt_series[-n:]], closes,
                                    os.path.join(outdir, "chart1_volume.png"))
            fig_no += 1
            imgs.append((p, "〖图%d〗" % fig_no))
            lines += ["〖图%d〗近10日两市成交额(沪+深综)与上证走势" % fig_no, ""]
        except Exception:
            degraded.append("图1")
    else:
        degraded.append("图1数据")

    # ===== 1.2 资金主线(原模块三, v3 并入大盘) =====
    fl = data.sector_flows(8, 6, asof=trade_date)   # v3.7.1: 盘前"今日"口径修复
    if not fl["inflow"] and not fl["outflow"]:
        degraded.append("板块资金流")
    def flow_txt(rows, sign):
        out = []
        for r in rows[:5]:
            streak = flow_streak(hist + [{"flows": fl}], r["name"], sign) if hist else 1
            tag = "·连续%d日" % streak if streak >= 2 else ""
            p = r.get("pct")
            pct_s = ("%+.1f%%" % p) if p is not None and abs(p) > 0.005 else ""
            out.append("%s(%+.1f亿%s%s)" % (r["name"], r["amount"], (", "+pct_s) if pct_s else "", tag))
        return "、".join(out)
    lines += ["### 1.2 资金主线", "",
              "**主力净流入**：" + (flow_txt(fl["inflow"], 1) or "未获取"), "",
              "**主力净流出**：" + (flow_txt(fl["outflow"], -1) or "未获取"), ""]
    try:
        p = charts.chart_flow(fl["inflow"], fl["outflow"], os.path.join(outdir, "chart2_flow.png"))
        if p:
            fig_no += 1
            imgs.append((p, "〖图%d〗" % fig_no))
            lines += ["〖图%d〗行业主力资金净额（红入绿出）" % fig_no, ""]
    except Exception:
        degraded.append("图2")

    # ===== 1.3 情绪梯队(原模块二, v3 并入大盘) =====
    lines += ["### 1.3 情绪梯队", ""]
    gainers = data.top_gainers_20d(15)
    if not gainers:
        degraded.append("涨幅榜")
    jx, jx_err = data.jingxuan_members()
    if jx_err:
        degraded.append("精选表联动(%s)" % jx_err)
    final_pool = _load_final_pool()
    # v3.9.3: 删除1.3冗余表格(与图3数据完全重复), 保留连板梯队一行+图表;
    # 精选表/终选池标签已由charts.chart_gainers在图中标注(★/◎), 无需正文重复
    if not gainers:
        lines.append("(近20日涨幅榜未获取)")
    lb = data.lianban_ladder()
    if lb:
        hi_lb = [x for x in lb if x["days"] >= 4]      # 一行化: 只点名≥4板
        tail = "、".join("%s(%d板)" % (x["name"], x["days"]) for x in hi_lb) if hi_lb else "无"
        lines += ["", "**连板梯队**（≥2连板 %d 只｜≥4板：%s）" % (len(lb), tail)]
    try:
        p = charts.chart_gainers(gainers, os.path.join(outdir, "chart3_gainers.png"))
        fig_no += 1
        imgs.append((p, "〖图%d〗" % fig_no))
        lines += ["", "〖图%d〗近20日涨幅榜 Top15（★=L2精选表 ◎=十倍股终选池）" % fig_no, ""]
    except Exception:
        degraded.append("图3")
    lines += ["⟦CLAUDE: 今日主线一句话——先读同目录 notes_for_claude.md 素材包(昨日vs今日资金/连板/量能对比), 再结合上方数据写1-2句：主线是延续/切换/新起⟧", ""]

    # ===== 1.4 财报高增Top20(v3.4 2026-11-16: 单季归母>40% × 披露后涨幅) =====
    emom, emom_err = None, None
    try:
        emom, emom_err = data.earnings_momentum(20)
    except Exception as ex:
        emom_err = str(ex)[:30]
    lines += ["### 1.4 财报高增Top20（单季归母>40% × 披露后涨幅 × 十倍股分诊）", ""]
    tri = None
    if emom and emom["rows"]:
        tri = data.tenscreener_triage([t["code"] for t in emom["rows"]],
                                      {t["code"]: t["name"] for t in emom["rows"]})
        if not tri:
            degraded.append("十倍股分诊(tenscreener)")
    _zh = {"uptrend": "趋势", "pullback": "回调", "left": "左侧"}

    def _tri_cell(code):
        r = (tri or {}).get(code)
        if not r:
            return "—"
        g, st = r.get("grade"), r.get("state")
        if g == "done":
            return "**❌已兑现·走完%.1fx**" % (r.get("multiple") or 0)
        if g in ("A", "B"):
            return "**%s·%s%.0f%%**" % (g, _zh.get(st, st), 100 - (r.get("near_high_ratio") or 100))
        if g == "C":
            return "C·闸门未过"
        return "—"

    if emom and emom["rows"]:
        lines += ["> 口径: %s单季归母同比>40%%且≥1亿, 候选=单季归母Top100, 按「披露日收盘→最新收盘」涨幅排序(前复权, 基准价缓存)" % emom["period_label"], "",
                  "> 十倍股分诊(v3.5): tenscreener生命周期硬判——已涨≥5倍+回撤≥30%+反弹未过前高9折=**已兑现非候选**; A=趋势候选过闸 B=左侧/回调过闸 C=闸门未过", "",
                  "| 标的 | 单季归母 | 单季同比 | 披露日 | 披露后涨幅 | 连续在榜 | 十倍股分诊 |",
                  "|---|---:|---:|---|---:|---:|---|"]
        for t in emom["rows"]:
            lines.append("| %s(%s) | %s亿 | +%.0f%% | %s | **%+.1f%%** | %d天 | %s |" % (
                t["name"], t["code"], t["np_yi"], t["yoy_pct"], t["disc_date"],
                t["chg_pct"], t["streak"], _tri_cell(t["code"])))
        lines += [""]
    else:
        emom_msg = emom_err or "无数据"
        lines += ["(财报高增榜未获取: %s)" % emom_msg, ""]
        degraded.append("财报高增榜(%s)" % emom_msg[:24])

    # ===== 1.5 披露后涨幅Top20·无业绩门槛(v4.4, 2026-12-11) =====
    # 与1.4互补: 1.4看"高增→涨幅"(基本面驱动), 本节看"涨幅→业绩"(市场驱动)
    # 交集=双驱动★, 差集=纯题材/预期先行
    try:
        eg = data.earnings_gain_momentum(20)
    except Exception:
        eg = []
    if eg:
        _14codes = {t["code"] for t in (emom or {}).get("rows", []) or []}
        lines += ["### 1.5 披露后涨幅Top20（无业绩门槛 × 市场选择）", "",
                  "> 口径: 三季报披露的股票, 按10月以来区间涨跌幅排序(不限增速) — "
                  "看市场实际在奖励谁; ★=同时入选1.4高增榜(双驱动:业绩+涨幅)", "",
                  "| 标的 | 披露后涨幅 | 单季归母同比 | 驱动 |",
                  "|---|---:|---:|---|"]
        for t in eg:
            dual = t["code"] in _14codes
            yoy_s = ("%+.0f%%" % t["yoy_pct"]) if t.get("yoy_pct") is not None else "--"
            if dual:
                drv = "★双驱动"
            elif t.get("yoy_pct") is not None and t["yoy_pct"] > 40:
                drv = "✅有业绩(未入1.4)"
            elif t.get("yoy_pct") is not None and t["yoy_pct"] > 0:
                drv = "⚠业绩偏弱(+%d%%)" % t["yoy_pct"]
            else:
                drv = "❌无业绩/亏损"
            lines.append("| %s(%s) | **%+.1f%%** | %s | %s |" % (
                t["name"], t["code"], t["chg_pct"], yoy_s, drv))
        lines += [""]
    else:
        lines += ["### 1.5 披露后涨幅Top20（未获取）", ""]

    # ===== 1.6 行业高频指标(v3.6: 通用指标注册表, 配置驱动不绑个人持仓) =====
    try:
        inds = data.industry_indicators()
    except Exception:
        inds = []
        degraded.append("行业高频指标")
    if inds:
        _frq = {"daily": "日更", "weekly": "周更", "monthly": "月更"}
        lines += ["### 1.5 行业高频指标（注册表驱动）", "",
                  "| 指标 | 最新值 | 涨跌 | 频率 | 备注 |", "|---|---:|---:|---|---|"]
        for it in inds:
            v = it["value"]
            lines.append("| %s | %s | %s | %s | %s |" % (
                it["name"],
                "{:,.2f}".format(v) if isinstance(v, (int, float)) else str(v or "—"),
                ("%+.2f%%" % it["chg_pct"]) if it["chg_pct"] is not None else "—",
                _frq.get(it["freq"], it["freq"]), it.get("note") or ""))
        lines.append("")

    # ===== 二、关注标的(全息卡; v3: 公告归板块三, 此处不再列) =====
    wl = load_watchlist()
    lines += ["## 第二部分 · 重点标的分析", ""]
    if not wl:
        lines += ["（未设定关注列表。`--set 代码:成本` 为持仓组, `--add 代码` 为观察组。）", ""]
    # v4.0.3: 腾讯单股优先(完整字段), push2单股只补充主力资金
    batch = {}
    for s_ in wl:
        _c = str(s_.get("code") or "").split(".")[0]
        # ① 腾讯单股(可靠+完整字段)
        try:
            batch[_c] = data.stock_quote_tx(_c)
        except Exception:
            batch[_c] = {}
        # ② push2单股补充主力资金
        try:
            _q = data.stock_quote(_c)
            if _q and _q.get("main_inflow_wan") is not None:
                if _c not in batch or not batch[_c].get("price"):
                    batch[_c] = _q
                else:
                    batch[_c]["main_inflow_wan"] = _q["main_inflow_wan"]
        except Exception:
            pass
    if wl and not batch:
        degraded.append("批量行情(ulist)")
    fund = data.fundamentals_threeline([s["code"] for s in wl]) if wl else {}
    if wl and not fund:
        degraded.append("财报三线(问财)")
    holdings = [s for s in wl if s.get("cost")]
    watchings = [s for s in wl if not s.get("cost")]
    if holdings:
        lines += ["### 持仓组（track 退出信号）", ""]
    elif watchings:
        lines += ["### 观察组（watch 确认信号）", ""]
    wl_snap = {}
    for s in holdings + watchings:
        code = s["code"].split(".")[0]
        q = batch.get(code) or {}
        if not q:
            try:
                q = data.stock_quote(code)
            except Exception:
                lines += ["### %s（行情获取失败）" % code, ""]
                degraded.append("行情:%s" % code)
                continue
        k = data.stock_kline(code, 250)
        # --date 模式: 从K线取指定日收盘价(替代实时行情)
        if getattr(args, "date", None):
            k_filtered = [r for r in k if r["date"] <= trade_date]
            if k_filtered:
                q["price"] = k_filtered[-1]["close"]
                prev_close = k_filtered[-2]["close"] if len(k_filtered) >= 2 else None
                if prev_close:
                    q["chg"] = round((q["price"] / prev_close - 1) * 100, 2)
            k = k_filtered  # K线也截取到指定日
        closes = [r["close"] for r in k]
        vols = [r.get("volume") for r in k]
        hi52 = max(closes) if len(closes) >= 60 else None
        trig = max(closes[-20:]) if len(closes) >= 20 else None
        off52 = round((q["price"] / hi52 - 1) * 100, 1) if (q.get("price") and hi52) else None
        cost = s.get("cost")
        group_tag = "·持仓" if cost else "·观察"
        if cost:
            pnl = round((q["price"] / cost - 1) * 100, 1) if (cost and q.get("price")) else None
            tail = ("｜距成本 %+.1f%%" % pnl) if pnl is not None else ""
        else:
            conv = round((trig / q["price"] - 1) * 100, 1) if (trig and q.get("price")) else None
            tail = ("｜触发位还需 +%s%%" % conv) if conv is not None else ""
        lines += ["### %s（%s）%s" % (q.get("name") or s.get("name") or code, code, group_tag), "",
                  "现价 **%s**（%s%%）｜换手 %s%%｜市值 %s亿｜PE %s｜主力净流入 **%s**" % (
                      fmt(q.get("price")), fmt(q.get("chg"), "%+.2f"), fmt(q.get("turnover_pct")),
                      "{:,}".format(q["mktcap_yi"]) if q.get("mktcap_yi") else "—",
                      fmt(q.get("pe_ttm"), "%.1f"),
                      ("%+.0f万" % q["main_inflow_wan"]) if q.get("main_inflow_wan") not in (None, 0) else "—"),
                  "距一年新高 **%s%%**%s｜右侧触发位(20日高) %.2f%s" % (
                      off52 if off52 is not None else "—", tail, trig or 0,
                      " ←已进入触发区" if (trig and q.get("price") and q["price"] >= trig * 0.995) else "")]
        # 财报三线(E1预警)
        f3 = fund.get(code)
        if f3 and any(v is not None for v in f3.values()):
            vals = (f3.get("rev_yoy"), f3.get("np_yoy"), f3.get("ded_yoy"))
            flags = [("✓" if (v is not None and v >= PASS_LINE) else "✗") for v in vals]
            e1 = " ⚠E1增速预警" if all(v is not None and v < PASS_LINE for v in vals) else ""
            lines.append("财报三线(最新报告期): 营收%s%% 归母%s%% 扣非%s%% %s%s" % (
                fmt(vals[0], "%.0f"), fmt(vals[1], "%.0f"), fmt(vals[2], "%.0f"),
                "/".join(flags), e1))
        # 合同负债(v3.3, 2026-11-14): 订单先行指标, 预收款模式公司才有意义;
        # 连续2季环比净增萎缩才亮⚠(单季承压多因交付旺季消耗, 非订单退潮)
        cl_sm = None
        try:
            cl = data.contract_liab(code, 4)
            if cl and (cl[0].get("cl_yi") or 0) >= 0.5:   # 余额≈0 视为非预收模式, 不渲染
                ds = [r for r in cl if r.get("d_yi") is not None]
                seq_txt = "→".join("%.1f" % r["cl_yi"] for r in reversed(cl))
                d_txt = "｜".join("%+.1f亿" % r["d_yi"] for r in reversed(ds)) if ds else ""
                warn = (" ⚠新签退潮预警" if len(ds) >= 2 and all(r["d_yi"] < 0 for r in ds[:2])
                        else "")
                lines.append("合同负债(订单先行): %s亿(近%d季 %s)%s%s" % (
                    cl[0]["cl_yi"], len(cl), seq_txt,
                    ("｜环比 " + d_txt) if d_txt else "", warn))
                cl_sm = {"date": cl[0]["date"], "cl_yi": cl[0]["cl_yi"],
                         "deltas": [{"date": r["date"], "d_yi": r["d_yi"]} for r in ds],
                         "warn": bool(warn)}
        except Exception:
            degraded.append("合同负债:%s" % code)
        # 事件区: 解禁 + 披露
        unl = data.unlock_calendar(code, 90)
        if unl:
            u = unl[0]
            lines.append("⏰解禁: %s %s万股(约%s亿, 占总股本%s%%)%s" % (
                u["date"], "{:,.0f}".format(u["shares_wan"]), u["mcap_yi"], u["ratio_pct"],
                " ⚠占流通盘比例高" if u["ratio_pct"] >= 5 else ""))
        nrd = data.next_report_date(code)
        if nrd:
            days_to = (datetime.date.fromisoformat(nrd["date"]) - datetime.date.today()).days
            lines.append("📅下期披露: %s(%s) 预约 %s, 还有 %d 天" % (
                nrd["year"], {"1": "一季报", "2": "中报", "3": "三季报", "4": "年报"}.get(nrd["type"], "报告"),
                nrd["date"], days_to))
        if code in jx:
            j = jx[code]
            lines.append("精选表: %s分 · %s · %s" % (j.get("score"), j.get("stage"), j.get("action")))
        news = data.stock_news(q.get("name") or "", 3)
        if news:
            lines += ["相关新闻：" + "；".join("%s" % n["title"][:30] for n in news[:3])]
        # 研报雷达(v4.3, hibor替代东财): 近7日, 标题+链接+机构+评级
        try:
            hib_reps = data.hibor_reports_recent(q.get("name") or code, days=7)
            if hib_reps:
                lines.append("研报(近7日 %d 篇):" % len(hib_reps))
                for r in hib_reps[:5]:
                    if r["web_url"]:
                        lines.append("- [%s](%s) %s | %s | %s" % (
                            r["title"], r["web_url"], r["broker"], r["date"], r["rating"]))
                    else:
                        lines.append("- %s | %s | %s" % (r["title"], r["broker"], r["date"]))
        except Exception:
            pass
        lines.append("")
        wl_snap[code] = {"price": q.get("price"), "main_inflow_wan": q.get("main_inflow_wan"), "trig": trig}
        if cl_sm:
            wl_snap[code]["contract_liab"] = cl_sm
        mf60 = []
        # 持仓组专属: 近N日主力资金流序列 + 吸筹/出逃形态标注(2026-11-03新增)
        if cost:
            try:
                mf = data.stock_moneyflow_daily(code, 10)
                if len(mf) >= 3:
                    close_by_date = {r0["date"]: r0["close"] for r0 in k}
                    absorb = panic = 0   # 吸筹=跌日主力买; 出逃=涨日主力卖
                    streak = 0
                    for i, m in enumerate(mf):
                        cl = close_by_date.get(m["date"])
                        chg = None
                        if cl and i > 0:
                            prev_close = close_by_date.get(mf[i - 1]["date"])
                            if prev_close:
                                chg = (cl / prev_close - 1) * 100
                        if chg is not None:
                            if chg < 0 and m["main_yi"] > 0:
                                absorb += 1
                            elif chg > 0 and m["main_yi"] < 0:
                                panic += 1
                    for m in reversed(mf):
                        if m["main_yi"] > 0:
                            streak += 1
                        else:
                            break
                    out_streak = 0
                    for m in reversed(mf):
                        if m["main_yi"] < 0:
                            out_streak += 1
                        else:
                            break
                    if streak >= 2:
                        verdict = "连续%d日净流入" % streak
                    elif out_streak >= 2:
                        verdict = "连续%d日净流出⚠" % out_streak
                    else:
                        verdict = ""
                    pattern = []
                    if absorb >= 3:
                        pattern.append("跌日吸筹×%d(主力接散户筹码)" % absorb)
                    if panic >= 3:
                        pattern.append("涨日出逃×%d⚠" % panic)
                    # v3: 逐日序列留图内(60日全息图), 正文一行摘要
                    net5 = round(sum(m["main_yi"] for m in mf[-5:]), 2)
                    lines.append("主力资金: 近5日净额 **%+.2f亿**%s%s" % (
                        net5, ("｜" + verdict) if verdict else "",
                        ("｜" + "，".join(pattern)) if pattern else ""))
                    mf60 = data.stock_moneyflow_daily(code, 60)
            except Exception:
                mf60 = []
                pass
        # 买方画像(v3.2, 2026-11-12): 大单结构+席位打标, 确定性渲染, 失败降级不阻塞
        try:
            plines, psm = profile.profile_lines(code, q.get("name") or "")
            if plines:
                lines += plines
            if psm:
                wl_snap[code]["profile"] = psm
        except Exception:
            degraded.append("买方画像:%s" % code)
        try:
            n60 = min(60, len(k))
            fig_no += 1
            anchor = "〖图%d〗%s 近60日量价+主力资金" % (fig_no, q.get("name") or code)
            p = charts.chart_stock(q.get("name") or code,
                                   [r["date"] for r in k[-n60:]], closes[-n60:], vols[-n60:],
                                   cost=cost, high52=hi52, trigger=trig,
                                   out=os.path.join(outdir, "chart%d_%s.png" % (fig_no, code)),
                                   main_flows=mf60)
            if p:
                imgs.append((p, anchor[:4]))
                lines += [anchor, ""]
        except Exception:
            pass

    # ===== 三、公告解读(原四B雷达, v3 升级独立板块; 异常不阻塞复盘) =====
    # ===== v4.0: 每只标的信息面(见闻搜索关键词聚合) =====
    for s_ in wl:
        _code = str(s_.get("code") or "").split(".")[0]
        _name = s_.get("name") or _code
        try:
            _news = data.stock_news_aggregate(_code, _name, limit=3)
        except Exception:
            _news = []
        if _news:
            lines += ["", "**" + _name + "·见闻**", ""]
            for n in _news[:4]:
                lines.append("- (%s) %s" % ((n.get("time") or "")[:10], n["title"][:70]))

    try:
        _radar_days = 2
        if prev and prev.get("date"):
            try:
                _radar_days = max(2, (datetime.date.today()
                                      - datetime.date.fromisoformat(prev["date"])).days)
            except Exception:
                pass
        radar_lines, ann_new, ann_pdf = announcement_radar(wl, outdir, days=_radar_days)
        lines += radar_lines
        print("[radar] 新公告%d条, 带PDF解读%d条" % (ann_new, ann_pdf), flush=True)
        # ===== 3.2 互动问答(v3.6: 互动易, 深市; 沪市e互动有会话墙暂缺——通用渠道,
        #      watchlist 出现深市标的即自动生效) =====
        qa_lines = []
        for s in wl:
            _code = str(s.get("code")).split(".")[0]
            _name = s.get("name") or _code
            try:
                qas = data.irm_qa_recent(_name, _code, days=max(_radar_days, 3))
            except Exception:
                qas = []
            if not qas:
                continue
            qa_lines.append("- **%s(%s)**：" % (_name, _code))
            for qa in qas[:3]:
                _a = (" → 答：%s" % qa["a"][:70]) if qa["a"] else "（暂未回复）"
                qa_lines.append("  - (%s) 问：%s%s" % (qa["date"][5:], qa["q"][:80], _a))
        if qa_lines:
            lines += ["### 3.2 互动问答（互动易 · 深市）", "",
                      "> 散户/机构在问什么、董秘怎么答——业绩相关问答是先行温度计", ""] + qa_lines + [""]
    except Exception as ex:
        lines += ["## 三、公告解读", "> ⚠ 公告源异常(不影响其余模块): %s" % str(ex)[:80], ""]

    # ===== 3.3 持仓标的信息面雷达(v3.9.2, 2026-11-24) =====
    # 只搜watchlist标的相关的纪要/电话会/调研/新闻, 不做泛搜
    mt_lines, mt_seen_titles = [], set()
    for s_ in wl:
        _n = s_.get("name") or ""
        _code = str(s_.get("code") or "").split(".")[0]
        if not _n:
            continue
        # 每只标的搜4组关键词(精确匹配)
        for _suffix in [" 电话会", " 调研", " 闭门会", " 纪要"]:
            _kw = _n + _suffix
            try:
                _notes = data.meeting_notes_search(_kw, limit=3)
            except Exception:
                _notes = []
            for nt in _notes:
                _t = nt.get("title") or ""
                if not _t or _t in mt_seen_titles:
                    continue
                # 标题必须含标的名或代码(确保相关)
                if _n in _t or _code in _t:
                    mt_seen_titles.add(_t)
                    _time = (nt.get("time") or "")[:10]
                    _sum = (nt.get("summary") or "").replace("<em>","").replace("</em>","")
                    mt_lines.append("- **%s**: (%s) %s%s" % (_n, _time, _t[:70],
                        (" — %s..." % _sum[:100]) if _sum else ""))
    # 补一轮: 直接搜标的名称(不带后缀), 捞业绩说明会公告等
    for s_ in wl:
        _n = s_.get("name") or ""
        if not _n:
            continue
        try:
            _notes = data.meeting_notes_search(_n, limit=5)
        except Exception:
            _notes = []
        for nt in _notes:
            _t = nt.get("title") or ""
            if not _t or _t in mt_seen_titles:
                continue
            if _n in _t and any(k in _t for k in ["电话会","调研","纪要","业绩说明","闭门会","分析师"]):
                mt_seen_titles.add(_t)
                _time = (nt.get("time") or "")[:10]
                _sum = (nt.get("summary") or "").replace("<em>","").replace("</em>","")
                mt_lines.append("- **%s**: (%s) %s%s" % (_n, _time, _t[:70],
                    (" — %s..." % _sum[:100]) if _sum else ""))
    if mt_lines:
        lines += ["### 2.5 持仓标的信息面（电话会/调研/纪要）", "",
                  "> 机构信息面——持仓标的的电话会纪要/调研记录/闭门会观点", ""] + mt_lines[:8] + [""]
    else:
        lines += ["### 2.5 持仓标的信息面（电话会/调研/纪要）", "",
                  "持仓标的近无相关纪要(电话会/调研在财报季密集出现)。", ""]

    # ===== 四、三行小结 + 五、昨日观察回检 =====
    trend = (msh or {}).get("trend", "—")
    top_in = fl["inflow"][0]["name"] if fl["inflow"] else "—"
    top_out = fl["outflow"][0]["name"] if fl["outflow"] else "—"
    lines += ["## 第三部分 · 总结与展望", "",
              "- 定性：⟦CLAUDE: 依据指数分化与涨跌家数(及素材包中昨日对比), 一句话定性今日市场⟧",
              "- 最重要信号：主力主攻 **%s**、出逃 **%s**；M短线=%s%s" % (
                  top_in, top_out, trend,
                  " 年线β=%s" % msh.get("beta") if msh and msh.get("beta") else ""),
              "- 明日观察：⟦CLAUDE: 写1-3个具体观察点(价位/事件/数据), 必须可机检(明日自动回检), 如「上证站稳XXXX」「XX突破YY.ZZ」⟧", ""]

    # 昨日观察回检(机检部分)
    checks = _recheck_yesterday(prev, batch, sh_rows, msh)
    if prev or checks:
        lines += ["## 第四部分 · 昨日观察回检", ""]
        for c in checks:
            lines.append("- %s：**%s**（昨日说「%s」）" % (c["desc"], c["result"], c["quote"]))
        yw = None
        if prev:
            for dd in sorted({d.get("date") for d in hist
                              if d.get("date") and d.get("date") != trade_date}, reverse=True):
                yw = parse_yesterday_watch(os.path.join(OUTROOT, dd))
                if yw:
                    break
        if yw:
            lines.append("- ⟦CLAUDE: 对照昨日观察原文「%s」, 补充机检覆盖不到的判断: 哪条兑现/哪条落空, 一句话⟧" % yw[:60])
        lines.append("")

    if degraded:
        lines += ["---", "**本次数据降级项**：%s（不影响主流程, 次日重跑可恢复）" % "；".join(degraded), ""]

    SUMMARY = ["## 📋 30秒摘要", "", "⟦CLAUDE: ①定性 ②最大信号 ③持仓状态 ④明日关键——4行⟧", "", "---", ""]
    md = "\n".join(SUMMARY + lines)
    # 30秒摘要占位(v4.2, Claude润色段回填)

    md_path = os.path.join(outdir, "review.md")
    open(md_path, "w").write(md)

    # machine.jsonl append(时间序列, 一日一行; 在 .gitignore 保护下)
    snap = {"date": trade_date,
            "overnight": [{"l": x["label"], "c": x["chg_pct"]} for x in (og or [])],
            "indices": ov, "breadth": br,
            "total_amount_yi": total_amt, "amount_state": amt_state,
            "ma": {k: msh.get(k) for k in ("ma5", "ma20", "ma250", "trend", "beta")} if msh else None,
            "flows": {"inflow": fl["inflow"], "outflow": fl["outflow"]},
            "lianban": [{"name": x["name"], "days": x["days"]} for x in lb],
            "gainers_top5": [{"name": g["name"], "pct": g["pct"]} for g in gainers[:5]],
            "earnings_momentum": [{"name": t["name"], "code": t["code"], "chg_pct": t["chg_pct"],
                                   "yoy_pct": t["yoy_pct"], "np_yi": t["np_yi"],
                                   "tri": ((tri or {}).get(t["code"]) or {}).get("grade")}
                                  for t in (emom or {}).get("rows", [])[:10]],
            "watchlist": wl_snap,
            "degraded": degraded}
    # 幂等: 同日重跑先剔除旧今日行(时间序列一日一行)
    keep = []
    if os.path.exists(MACHINE):
        for line in open(MACHINE):
            try:
                if json.loads(line.strip()).get("date") != trade_date:
                    keep.append(line.rstrip("\n"))
            except Exception:
                keep.append(line.rstrip("\n"))
    with open(MACHINE, "w") as f:
        for line in keep:
            f.write(line + "\n")
        f.write(json.dumps(snap, ensure_ascii=False) + "\n")

    # 判断素材包(Claude 润色前必读, 不进正稿)
    _write_notes(outdir, hist, fl, lb, prev, amt_series, checks)

    json.dump({"trade_date": trade_date, "imgs": [(p, a) for p, a in imgs], "degraded": degraded},
              open(os.path.join(outdir, "manifest.json"), "w"), ensure_ascii=False, indent=1)
    return md_path, trade_date


def _load_final_pool():
    """十倍股终选池(可选联动): finance-analysis 最新筛选目录下的 l3_final_ranked.json。"""
    import glob
    p = sorted(glob.glob(os.path.expanduser(
        "~/Documents/work/finance-analysis/0 分析结果/*/l3_final_ranked.json")))
    if not p:
        return None
    try:
        return {r["name"] for r in json.load(open(p[-1]))}
    except Exception:
        return None


def _recheck_yesterday(prev, batch, sh_rows, msh_today):
    """机检昨日观察: 触发位突破 / MA5 站守。返回 [{desc, result, quote}]。"""
    out = []
    if not prev:
        return out
    ymd = prev.get("date")
    prev_wl = prev.get("watchlist") or {}
    close_today = sh_rows[-1]["close"] if sh_rows else None
    for code, w in prev_wl.items():
        trig = w.get("trig")
        price = (batch.get(code) or {}).get("price")
        if trig and price:
            hit = price >= trig * 0.995
            out.append({"desc": "%s 触发位%.2f" % (code, trig),
                        "result": "已突破✅(现价%.2f)" % price if hit else "未突破(现价%.2f)" % price,
                        "quote": "20日高%.2f" % trig})
    ma5_y = ((prev.get("ma") or {}).get("ma5"))
    if ma5_y and close_today:
        out.append({"desc": "上证MA5(%s)" % ma5_y,
                    "result": "站稳✅(收盘%.2f)" % close_today if close_today >= ma5_y else "失守(收盘%.2f)" % close_today,
                    "quote": "MA5=%s" % ma5_y})
    return out


def _write_notes(outdir, hist, fl, lb_today, prev, amt_series, checks):
    """判断素材包: 昨日vs今日的资金/连板/量能对比 + 回检结果。Claude 润色前必读。"""
    if not prev:
        return
    L = ["# 素材包(Claude润色用, 不进正稿) — %s vs 今日" % prev.get("date"), ""]
    pin = {r["name"]: r for r in (prev.get("flows") or {}).get("inflow") or []}
    tin = {r["name"]: r for r in fl["inflow"]}
    new_in = [n for n in tin if n not in pin]
    gone_in = [n for n in pin if n not in tin]
    if new_in:
        L.append("- 新进流入榜(切换信号): " + "、".join(new_in))
    if gone_in:
        L.append("- 退出流入榜(退潮信号): " + "、".join(gone_in))
    ylb = {x.get("name"): x.get("days") for x in prev.get("lianban") or []}
    if ylb:
        promo = []
        for x in lb_today:
            d = ylb.get(x["name"])
            if d and x["days"] > d:
                promo.append("%s(%s→%d板)" % (x["name"], d, x["days"]))
        tnames = set(x["name"] for x in lb_today)
        broke = ["%s(昨日%d板,今日出局)" % (n, d) for n, d in ylb.items() if n not in tnames]
        if promo:
            L.append("- 连板晋级: " + "、".join(promo))
        if broke:
            L.append("- 连板断板: " + "、".join(broke[:6]))
    yamt = prev.get("total_amount_yi")
    if yamt and amt_series:
        L.append("- 量能: 昨日%s亿 → 今日%s亿(%s)" % (
            "{:,.0f}".format(yamt), "{:,.0f}".format(amt_series[-1]["amount_yi"]),
            amt_series[-1].get("amount_state", "")))
    if checks:
        L.append("- 昨日观察机检: " + "；".join("%s=%s" % (c["desc"], c["result"]) for c in checks))
    open(os.path.join(outdir, "notes_for_claude.md"), "w").write("\n".join(L) + "\n")


# ---------------- 飞书发布 ----------------

def _esc(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline(t):
    """md行内: **bold** → <b>。"""
    out, bold = [], False
    for part in _esc(t).split("**"):
        out.append(("<b>" if not bold else "</b>") + part if part or not bold else part)
        bold = not bold
    s = "".join(out)
    return s.replace("</b><b>", "").replace("<b></b>", "")


def md_to_xml_segments(md, img_by_anchor):
    """把 review.md 切成 [xml段, ('img', png), xml段, ...]。"""
    segs, buf, lines = [], [], md.split("\n")
    i = 0

    def flush():
        if buf:
            segs.append(("xml", "\n".join(buf)))
            del buf[:]

    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if not s:
            i += 1
            continue
        if s.startswith("〖图") and "〗" in s:
            anchor = s[:s.index("〗") + 1]
            png = img_by_anchor.get(anchor)
            flush()
            if png:
                segs.append(("img", png))
                cap = s[len(anchor):].strip()
                if cap:
                    segs.append(("xml", '<p align="center"><span text-color="gray">%s</span></p>' % _esc(cap)))
            else:
                buf.append("<p>%s</p>" % _esc(s))
            i += 1
            continue
        if s.startswith("### "):
            flush()
            segs.append(("xml", "<h3>%s</h3>" % _inline(s[4:])))
        elif s.startswith("## "):
            flush()
            segs.append(("xml", "<h2>%s</h2>" % _inline(s[3:])))
        elif s.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            head, body = rows[0], rows[1:]
            t = ['<table><thead><tr>']
            t += ['<th background-color="light-gray"><p>%s</p></th>' % _inline(c) for c in head]
            t.append("</tr></thead><tbody>")
            for r in body:
                t.append("<tr>" + "".join("<td><p>%s</p></td>" % _inline(c) for c in r) + "</tr>")
            t.append("</tbody></table>")
            segs.append(("xml", "".join(t)))
            continue
        elif s.startswith("- "):
            flush()
            items = []
            while i < len(lines) and lines[i].strip().startswith("- "):
                items.append(lines[i].strip()[2:])
                i += 1
            segs.append(("xml", "<ul>" + "".join("<li>%s</li>" % _inline(x) for x in items) + "</ul>"))
            continue
        else:
            buf.append("<p>%s</p>" % _inline(s))
        i += 1
    flush()
    return segs


def sh(cmd, cwd="/tmp", timeout=120):
    return subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True,
                          timeout=timeout).stdout.decode("utf-8", "ignore")


def folder_token():
    if os.path.exists(FEISHU_CACHE):
        try:
            tok = json.load(open(FEISHU_CACHE)).get("token")
            if tok:
                return tok
        except Exception:
            pass
    out = sh('lark-cli drive +create-folder --name "%s" --as user' % FOLDER_NAME)
    m = re.search(r'"(?:token|folder_token|url)":\s*"?([A-Za-z0-9]+)', out)
    if not m:
        raise RuntimeError("创建飞书文件夹失败: " + out[:200])
    tok = m.group(1)
    json.dump({"token": tok}, open(FEISHU_CACHE, "w"))
    return tok


def publish(md_path, trade_date):
    tok = folder_token()
    outdir = os.path.dirname(os.path.abspath(md_path))
    title = "%sA股复盘" % cn_date(trade_date)
    man = json.load(open(os.path.join(outdir, "manifest.json")))
    img_by_anchor = dict((a, os.path.basename(p)) for p, a in man.get("imgs", []))
    open(os.path.join(outdir, "stub.md"), "w").write("　")
    out = sh('lark-cli drive +import --file stub.md --type docx --name "%s" '
             '--folder-token %s --as user' % (title, tok), cwd=outdir)
    m = re.search(r'"token":\s*"([A-Za-z0-9]+)"', out)
    if not m:
        raise RuntimeError("创建文档失败: " + out[:300])
    doc = m.group(1)
    url = "https://my.feishu.cn/docx/" + doc
    # v3.5: 发布成功路径上, 把本日 pending 公告并入全局 seen(草稿永不烧公告)
    _pend = os.path.join(outdir, "ann_pending.json")
    if os.path.exists(_pend):
        _seen_fp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(md_path))),
                                "ann_seen.json")
        _seen = {}
        if os.path.exists(_seen_fp):
            try:
                _seen = json.load(open(_seen_fp, encoding="utf-8"))
            except Exception:
                _seen = {}
        try:
            _seen.update(json.load(open(_pend, encoding="utf-8")))
            json.dump(_seen, open(_seen_fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            os.remove(_pend)
        except Exception:
            pass
    md = open(md_path).read()
    segs = md_to_xml_segments(md, img_by_anchor)
    ok_img = total_img = 0
    for kind, val in segs:
        if kind == "xml":
            open(os.path.join(outdir, "seg.xml"), "w").write(val)
            sh('lark-cli docs +update --doc %s --command append --content "$(cat seg.xml)" --as user'
               % doc, cwd=outdir, timeout=120)
        else:
            total_img += 1
            r = sh("lark-cli docs +update --doc %s --command append "
                   "--content '<img path=\"@./%s\" width=\"820\"/>' --as user" % (doc, val),
                   cwd=outdir, timeout=180)
            ok_img += 1 if '"result": "success"' in r or '"ok": true' in r else 0
    return doc, url, ok_img, total_img


def main():
    ap = argparse.ArgumentParser(description="A股复盘 v2(手动运行)")
    ap.add_argument("--set", help="设定关注列表(带成本=持仓): 600519:1500.00,300750")
    ap.add_argument("--add", action="append", help="追加观察标的(可多次)")
    ap.add_argument("--remove", action="append", help="移除标的")
    ap.add_argument("--clear", action="store_true", help="清空关注列表")
    ap.add_argument("--list", action="store_true", help="仅列出关注列表")
    ap.add_argument("--date", help="指定交易日(YYYY-MM-DD,默认最新;用于回补历史复盘)")
    ap.add_argument("--no-publish", action="store_true", help="只生成md+图表, 不发飞书")
    ap.add_argument("--publish", help="发布指定日期(YYYY-MM-DD)的已生成报告")
    args = ap.parse_args()

    if args.list:
        print(json.dumps(load_watchlist(), ensure_ascii=False, indent=1))
        return 0
    stocks, changed = watchlist_ops(args)
    if changed:
        print("关注列表已更新:", json.dumps(stocks, ensure_ascii=False))
    if args.set or args.clear or args.add or args.remove:
        return 0
    if args.publish:
        md = os.path.join(OUTROOT, args.publish, "review.md")
        doc, url, ok, n = publish(md, args.publish)
        print("已发布:", url, "(插图 %d/%d)" % (ok, n))
        return 0
    md_path, trade_date = build(args)
    print("报告草稿:", md_path, "| 交易日:", trade_date)
    if args.no_publish:
        print("(未发布。润色后可用 --publish %s 发布)" % trade_date)
        return 0
    doc, url, ok, n = publish(md_path, trade_date)
    print("已发布:", url, "(插图 %d/%d)" % (ok, n))
    return 0


if __name__ == "__main__":
    sys.exit(main())
