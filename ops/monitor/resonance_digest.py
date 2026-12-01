#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三层共振结果日报（只读生产库 -> 飞书）。

通过 SSH 在生产机执行只读 SELECT（docker exec mariadb），在本地把
M/I/S 命中编码翻译成中文，输出：大盘、市场宽度、标签总览、强势行业、
候选及推荐理由（含为何未到“关注”）、顶部风险。
不写生产库、不改生产脚本；webhook 从 ~/.config/stock-monitor/feishu_webhook 读取。
DRY_RUN=1 仅打印不发送。
"""
import json
import os
import subprocess
import sys
import time
import datetime

KEY = os.environ.get(
    "INSTOCK_SSH_KEY", os.path.expanduser("~/.ssh/aliyun_miyao.pem")
)
HOST = os.environ.get("INSTOCK_SSH_HOST", "root@139.224.24.200")
LOCAL = (
    os.environ.get("INSTOCK_LOCAL") == "1"
    or os.path.isdir("/data/instock/app/cache/tushare_jobs")
)
FEISHU_FILE = os.path.expanduser("~/.config/stock-monitor/feishu_webhook")
DIR = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(DIR, "logs", "digest.log")

INDEX_NAME = {
    "000001.SH": "上证指数", "000016.SH": "上证50", "000300.SH": "沪深300",
    "000905.SH": "中证500", "000852.SH": "中证1000",
    "399001.SZ": "深证成指", "399006.SZ": "创业板指", "000688.SH": "科创50",
}
# 与 pull_index_daily.py INDEXES 保持一致；变更时同步下方远程 SQL 清单。
INDEX_ORDER = ["000001.SH", "000300.SH", "000016.SH", "399001.SZ",
               "399006.SZ", "000905.SH", "000852.SH", "000688.SH"]

# 命中编码 -> 中文（按方向区分含义；S7 为排除/红旗，不参与评分）
FLAG_TEXT = {
    "bottom": {
        "M1": "价格处历史低位分位", "M2": "估值处低位分位",
        "M3": "偏离年线超跌", "M4": "急跌后企稳/不再创新低",
        "M5": "缩量、抛压衰减", "M6": "跌停潮回落、情绪修复",
        "I1": "相对大盘抗跌", "I2": "行业指数处低位",
        "I3": "资金/换手转正", "I4": "行业估值处低位",
        "I5": "行业内上涨家数占优",
        "S1": "相对行业超跌", "S2": "估值处低位（PE分位/低于行业中位，亏损看PB）",
        "S3": "站上短期均线", "S4": "资金净流入/换手改善",
        "S5": "缩量企稳", "S6": "超卖+MACD收敛/近布林下轨",
    },
    "top": {
        "M1": "价格处历史高位", "M2": "估值处高位",
        "M3": "偏离年线过大", "M4": "放量滞涨",
        "M5": "跌破中期均线", "M6": "涨停情绪过热",
        "I1": "相对大盘走弱", "I2": "行业指数处高位",
        "I3": "资金连续流出", "I4": "行业估值偏高",
        "I5": "行业内上涨占比低",
        "S1": "相对行业走弱", "S2": "估值偏高",
        "S3": "跌破中期均线", "S4": "资金净流出",
        "S5": "放量滞涨/放量下跌", "S6": "超买/死叉/破布林中轨",
    },
}

REMOTE = r"""
set +e
Q(){ docker exec InStockDbService mariadb --default-character-set=utf8mb4 -uroot -proot instockdb -N -e "$1" 2>/dev/null; }
D="$(Q "SELECT MAX(trade_date) FROM ts_resonance_daily;")"
[ -z "$D" ] && { echo "ERR|no_date"; exit 0; }
echo "D|$D"
Q "SELECT MAX(trade_date) FROM ts_raw_daily;" | sed 's/^/RAW|/'
Q "SELECT MAX(trade_date) FROM ts_signal_stock;" | sed 's/^/SIG|/'
Q "SELECT CONCAT_WS('|',i.ts_code,ROUND(i.close,2),ROUND(i.pct_chg,2),
   ROUND(i.open,2),ROUND(i.high,2),ROUND(i.low,2),ROUND(i.pre_close,2),
   ROUND(i.amount,0),IFNULL(ROUND(b.pe_ttm,1),'-'),IFNULL(ROUND(b.pb,2),'-'),
   IFNULL(ROUND(b.turnover_rate,2),'-'))
   FROM ts_index_daily i
   LEFT JOIN ts_index_dailybasic b ON b.trade_date=i.trade_date AND b.ts_code=i.ts_code
   WHERE i.trade_date='$D' AND i.ts_code IN
   ('000001.SH','000016.SH','000300.SH','000905.SH','000852.SH','399001.SZ','399006.SZ','000688.SH')
   ORDER BY FIELD(i.ts_code,'000001.SH','000300.SH','000016.SH','399001.SZ','399006.SZ','000905.SH','000852.SH','000688.SH');" \
 | sed 's/^/IDX|/'
Q "SELECT CONCAT_WS('|',ts_code,trade_date,ROUND(close,4),ROUND(amount,0))
   FROM ts_index_daily
   WHERE trade_date>=(SELECT MIN(trade_date) FROM
     (SELECT DISTINCT trade_date FROM ts_index_daily ORDER BY trade_date DESC LIMIT 70) x)
   AND ts_code IN
   ('000001.SH','000016.SH','000300.SH','000905.SH','000852.SH','399001.SZ','399006.SZ','000688.SH')
   ORDER BY ts_code,trade_date;" | sed 's/^/IDXH|/'
Q "SELECT CONCAT_WS('|',COUNT(*),IFNULL(SUM(pct_chg>0),0),IFNULL(SUM(pct_chg<0),0),
   ROUND(AVG(pct_chg),2),IFNULL(SUM(pct_chg>=9.5),0),IFNULL(SUM(pct_chg<=-9.5),0))
   FROM ts_raw_daily WHERE trade_date='$D';" | sed 's/^/BR|/'
Q "SELECT CONCAT_WS('|',
   IFNULL(SUM(pct_chg>5),0),IFNULL(SUM(pct_chg>0 AND pct_chg<=5),0),
   IFNULL(SUM(pct_chg=0),0),IFNULL(SUM(pct_chg<0 AND pct_chg>=-5),0),
   IFNULL(SUM(pct_chg<-5),0))
   FROM ts_raw_daily WHERE trade_date='$D';" | sed 's/^/BR2|/'
HIST_MIN_D="$(Q "SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM ts_raw_daily ORDER BY trade_date DESC LIMIT 60) x")"
HIST_COVER="$(Q "SELECT COUNT(*) FROM ts_market_breadth_daily WHERE trade_date>='${HIST_MIN_D}'")"
if [ "${HIST_COVER}" = "60" ]; then
Q "SELECT CONCAT_WS('|',trade_date,limit_up_approx_count,
   limit_down_approx_count,total_amount) FROM ts_market_breadth_daily
   WHERE trade_date>='${HIST_MIN_D}' ORDER BY trade_date;" | sed 's/^/HIST|/'
else
Q "SELECT CONCAT_WS('|',trade_date,IFNULL(SUM(pct_chg>=9.5),0),
   IFNULL(SUM(pct_chg<=-9.5),0),IFNULL(SUM(amount),0)) FROM ts_raw_daily
   WHERE trade_date>='${HIST_MIN_D}'
   GROUP BY trade_date ORDER BY trade_date;" | sed 's/^/HIST|/'
fi
Q "SELECT CONCAT_WS('|',SUM(bottom_label='关注'),SUM(bottom_label='观察'),
   SUM(bottom_label='回避'),SUM(bottom_label='证据不足'),ROUND(MAX(bottom_score),1))
   FROM ts_resonance_daily WHERE trade_date='$D';" | sed 's/^/SB|/'
Q "SELECT CONCAT_WS('|',SUM(top_label='关注'),SUM(top_label='观察'),
   SUM(top_label='回避'),SUM(top_label='证据不足'),ROUND(MAX(top_score),1))
   FROM ts_resonance_daily WHERE trade_date='$D';" | sed 's/^/ST|/'
Q "SELECT CONCAT_WS('|',ROUND(MIN(mkt_bottom),1),ROUND(MIN(mkt_top),1))
   FROM ts_resonance_daily WHERE trade_date='$D';" | sed 's/^/MKT|/'
Q "SELECT CONCAT_WS('|',i.industry,ROUND(i.score,0),IFNULL(i.label,''),
   IFNULL(i.hit_flags,''),IFNULL(ROUND(d.avg_pct_chg,2),'-'),
   IFNULL(ROUND(d.median_pe_ttm,1),'-'),IFNULL(d.n,'-'))
   FROM ts_signal_industry i
   LEFT JOIN ts_industry_daily d ON d.trade_date=i.trade_date AND d.industry=i.industry
   WHERE i.trade_date='$D' AND i.direction='bottom'
   ORDER BY i.score DESC LIMIT 8;" | sed 's/^/IND|/'
Q "SELECT CONCAT_WS('|',i.industry,ROUND(i.score,0),IFNULL(i.label,''),
   IFNULL(i.hit_flags,''),IFNULL(ROUND(d.avg_pct_chg,2),'-'),
   IFNULL(ROUND(d.median_pe_ttm,1),'-'),IFNULL(d.n,'-'))
   FROM ts_signal_industry i
   LEFT JOIN ts_industry_daily d ON d.trade_date=i.trade_date AND d.industry=i.industry
   WHERE i.trade_date='$D' AND i.direction='top'
   ORDER BY i.score DESC LIMIT 8;" | sed 's/^/INDT|/'
Q "SELECT CONCAT_WS('|',direction,SUM(label='关注'),SUM(label='观察'),
   SUM(label='回避'),COUNT(*),ROUND(MAX(score),1))
   FROM ts_signal_industry WHERE trade_date='$D' GROUP BY direction;" \
 | sed 's/^/INDD|/'
Q "SELECT CONCAT_WS('|',r.code,r.name,r.industry,ROUND(r.bottom_score,1),
   IFNULL(r.bottom_label,''),IFNULL(r.bottom_confidence,''),
   ROUND(r.mkt_bottom,0),ROUND(r.ind_bottom,0),ROUND(r.stk_bottom,0),
   IFNULL(i.hit_flags,''),IFNULL(s.hit_flags,''))
   FROM ts_resonance_daily r
   LEFT JOIN ts_signal_industry i ON i.trade_date=r.trade_date AND i.industry=r.industry AND i.direction='bottom'
   LEFT JOIN ts_signal_stock s ON s.trade_date=r.trade_date AND s.code=r.code AND s.direction='bottom'
   WHERE r.trade_date='$D'
   ORDER BY FIELD(r.bottom_label,'关注','观察','回避','证据不足'), r.bottom_score DESC LIMIT 5;" \
 | sed 's/^/CAND|/'
Q "SELECT CONCAT_WS('|',r.code,r.name,r.industry,ROUND(r.top_score,1),
   IFNULL(r.top_label,''),ROUND(r.mkt_top,0),ROUND(r.ind_top,0),ROUND(r.stk_top,0),
   IFNULL(i.hit_flags,''),IFNULL(s.hit_flags,''))
   FROM ts_resonance_daily r
   LEFT JOIN ts_signal_industry i ON i.trade_date=r.trade_date AND i.industry=r.industry AND i.direction='top'
   LEFT JOIN ts_signal_stock s ON s.trade_date=r.trade_date AND s.code=r.code AND s.direction='top'
   WHERE r.trade_date='$D'
   ORDER BY FIELD(r.top_label,'关注','观察','回避'), r.top_score DESC LIMIT 5;" \
 | sed 's/^/RISK|/'
Q "SELECT CONCAT_WS('|',r.code,r.name,IFNULL(ROUND(d.pct_chg,2),'-'),
   IFNULL(ROUND(b.pe_ttm,1),'-'),IFNULL(ROUND(b.total_mv/10000,0),'-'),
   ROUND(r.bottom_score,1),IFNULL(r.bottom_label,''),
   ROUND(r.mkt_bottom,0),ROUND(r.ind_bottom,0),ROUND(r.stk_bottom,0),IFNULL(sb.hit_flags,''),
   ROUND(r.top_score,1),IFNULL(r.top_label,''),IFNULL(st.hit_flags,''),
   IFNULL(r.industry,''),IFNULL(ib.label,''),IFNULL(it.label,''),ROUND(r.ind_top,0))
   FROM ts_resonance_daily r
   LEFT JOIN ts_raw_daily d ON d.trade_date=r.trade_date
     AND d.ts_code=CONCAT(r.code,CASE WHEN r.code LIKE '6%' THEN '.SH' ELSE '.SZ' END)
   LEFT JOIN ts_raw_daily_basic b ON b.trade_date=r.trade_date AND b.ts_code=d.ts_code
   LEFT JOIN ts_signal_stock sb ON sb.trade_date=r.trade_date AND sb.code=r.code AND sb.direction='bottom'
   LEFT JOIN ts_signal_stock st ON st.trade_date=r.trade_date AND st.code=r.code AND st.direction='top'
   LEFT JOIN ts_signal_industry ib ON ib.trade_date=r.trade_date AND ib.industry=r.industry AND ib.direction='bottom'
   LEFT JOIN ts_signal_industry it ON it.trade_date=r.trade_date AND it.industry=r.industry AND it.direction='top'
   WHERE r.trade_date='$D' AND r.code IN
   ('300750','600519','002594','688981','601318','300059',
    '000858','002714','601888','300308','300502','600036','601919')
   ORDER BY FIELD(r.code,
    '300750','600519','002594','688981','601318','300059',
    '000858','002714','601888','300308','300502','600036','601919');" \
 | sed 's/^/LEAD|/'
Q "
WITH focus AS (
  SELECT code FROM (
    SELECT code FROM ts_resonance_daily
    WHERE trade_date='$D' AND bottom_label IN ('关注','观察')
    ORDER BY FIELD(bottom_label,'关注','观察'), bottom_score DESC LIMIT 5
  ) bottom_focus
  UNION
  SELECT code FROM (
    SELECT code FROM ts_resonance_daily
    WHERE trade_date='$D'
    ORDER BY FIELD(top_label,'关注','观察','回避'), top_score DESC LIMIT 3
  ) top_focus
),
codes AS (
  SELECT code,
         CONCAT(code, CASE WHEN code LIKE '6%' THEN '.SH' ELSE '.SZ' END) AS ts_code
  FROM focus
),
cut AS (
  SELECT MIN(trade_date) AS min_d FROM (
    SELECT DISTINCT trade_date FROM ts_raw_daily
    WHERE trade_date<='$D' ORDER BY trade_date DESC LIMIT 80
  ) recent_dates
),
px0 AS (
  SELECT d.ts_code, d.close,
         LAG(d.close, 20) OVER w AS close_20,
         AVG(d.close) OVER (w ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
         AVG(d.close) OVER (w ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS ma60,
         ROW_NUMBER() OVER (PARTITION BY d.ts_code ORDER BY d.trade_date DESC) AS rn
  FROM ts_raw_daily d
  JOIN codes c ON c.ts_code=d.ts_code
  WHERE d.trade_date<='$D' AND d.trade_date>=(SELECT min_d FROM cut)
  WINDOW w AS (PARTITION BY d.ts_code ORDER BY d.trade_date)
),
px AS (SELECT ts_code, close, close_20, ma20, ma60 FROM px0 WHERE rn=1),
mf0 AS (
  SELECT m.ts_code, m.net_mf_amount,
         ROW_NUMBER() OVER (PARTITION BY m.ts_code ORDER BY m.trade_date DESC) AS rn
  FROM ts_raw_moneyflow m
  JOIN codes c ON c.ts_code=m.ts_code
  WHERE m.trade_date<='$D' AND m.trade_date>=DATE_SUB('$D', INTERVAL 25 DAY)
),
mf AS (
  SELECT ts_code, SUM(net_mf_amount) AS net5
  FROM mf0 WHERE rn<=5 GROUP BY ts_code
)
SELECT CONCAT_WS('|', c.code,
  IFNULL(ROUND(b.pe_ttm,1),'-'), IFNULL(ROUND(b.pb,2),'-'),
  IFNULL(ROUND((p.close/p.close_20-1)*100,1),'-'),
  IFNULL(ROUND((p.close/p.ma20-1)*100,1),'-'),
  IFNULL(ROUND((p.close/p.ma60-1)*100,1),'-'),
  IFNULL(ROUND(mf.net5/10000,2),'-'),
  IFNULL(ROUND(b.volume_ratio,2),'-'),
  IFNULL(ROUND(r.top_score,1),'-'), IFNULL(r.top_label,'-'))
FROM codes c
LEFT JOIN px p ON p.ts_code=c.ts_code
LEFT JOIN ts_raw_daily_basic b ON b.ts_code=c.ts_code AND b.trade_date='$D'
LEFT JOIN mf ON mf.ts_code=c.ts_code
LEFT JOIN ts_resonance_daily r ON r.code=c.code AND r.trade_date='$D'
ORDER BY c.code;" \
 | sed 's/^/MET|/'

# ===== 大盘增强分区（2026-11-30）：真实涨跌停/炸板/连板/估值分位/年线/量能分位/行业强弱 =====
Q "SELECT CONCAT_WS('|',total,n_up,n_down,n_flat,n_limit_up,n_limit_down,n_oneword_up,n_oneword_down,limit_up_total,limit_down_total)
   FROM ts_market_sentiment WHERE trade_date='$D';" | sed 's/^/SENT|/'
Q "WITH h AS (
 SELECT ts_code,trade_date,pe_ttm,pb,
  PERCENT_RANK() OVER (PARTITION BY ts_code ORDER BY pe_ttm) ppe,
  PERCENT_RANK() OVER (PARTITION BY ts_code ORDER BY pb) ppb
 FROM ts_index_dailybasic
 WHERE trade_date<='$D' AND trade_date>=DATE_SUB('$D',INTERVAL 10 YEAR) AND pe_ttm>0)
 SELECT CONCAT_WS('|',ts_code,ROUND(pe_ttm,1),ROUND(ppe*100,0),ROUND(pb,2),ROUND(ppb*100,0))
 FROM h WHERE trade_date='$D'
 AND ts_code IN ('000001.SH','000300.SH','000016.SH','399001.SZ','399006.SZ','000905.SH','000852.SH','000688.SH')
 ORDER BY FIELD(ts_code,'000001.SH','000300.SH','000016.SH','399001.SZ','399006.SZ','000905.SH','000852.SH','000688.SH');" | sed 's/^/VALPCT|/'
Q "WITH x AS (
 SELECT ts_code,trade_date,close,
  AVG(close) OVER (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) ma250
 FROM ts_index_daily
 WHERE ts_code IN ('000001.SH','000300.SH','000016.SH','399001.SZ','399006.SZ','000905.SH','000852.SH','000688.SH')
   AND trade_date<='$D')
 SELECT CONCAT_WS('|',ts_code,ROUND((close/ma250-1)*100,1)) FROM x WHERE trade_date='$D'
 ORDER BY FIELD(ts_code,'000001.SH','000300.SH','000016.SH','399001.SZ','399006.SZ','000905.SH','000852.SH','000688.SH');" | sed 's/^/MA250|/'
Q "WITH d AS (
 SELECT trade_date,total_amount,
  AVG(total_amount) OVER (ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) a60
 FROM ts_market_breadth_daily WHERE trade_date<='$D'),
 c AS (SELECT total_amount cur,a60 FROM d WHERE trade_date='$D'),
 w AS (SELECT total_amount FROM ts_market_breadth_daily WHERE trade_date<='$D' ORDER BY trade_date DESC LIMIT 250)
 SELECT CONCAT_WS('|',ROUND(c.cur/1e5,0),ROUND(c.cur/c.a60,2),
   ROUND(100*SUM(c.cur>=w.total_amount)/COUNT(*),0))
 FROM w CROSS JOIN c GROUP BY c.cur,c.a60;" | sed 's/^/AMT60|/'
Q "SELECT CONCAT_WS('|',
   COUNT(*),
   SUM(CASE WHEN d.close>=l.up_limit-0.001 THEN 1 ELSE 0 END),
   SUM(CASE WHEN d.high>=l.up_limit-0.001 AND d.close<l.up_limit-0.001 THEN 1 ELSE 0 END))
 FROM ts_raw_daily d JOIN ts_stk_limit l ON d.ts_code=l.ts_code AND d.trade_date=l.trade_date
 WHERE d.trade_date='$D' AND d.high>=l.up_limit-0.001;" | sed 's/^/BREAK|/'
Q "WITH cal AS (
 SELECT DISTINCT trade_date FROM ts_raw_daily WHERE trade_date<='$D' ORDER BY trade_date DESC LIMIT 60),
 cr AS (SELECT trade_date, ROW_NUMBER() OVER (ORDER BY trade_date) rn FROM cal),
 sealed AS (
 SELECT d.ts_code,d.trade_date,cr.rn FROM ts_raw_daily d
 JOIN ts_stk_limit l ON d.ts_code=l.ts_code AND d.trade_date=l.trade_date
 JOIN cr ON cr.trade_date=d.trade_date
 WHERE d.close>=l.up_limit-0.001),
 isl AS (
 SELECT ts_code,trade_date,rn, rn-ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date) grp FROM sealed),
 stk AS (SELECT ts_code,MAX(trade_date) last_d,COUNT(*) boards FROM isl GROUP BY ts_code,grp)
 SELECT CONCAT_WS('|',MAX(boards),SUM(boards>=2),SUM(boards>=3),SUM(boards>=4),COUNT(*))
 FROM stk WHERE last_d='$D';" | sed 's/^/STREAK|/'
Q "WITH cal AS (
 SELECT DISTINCT trade_date FROM ts_raw_daily WHERE trade_date<='$D' ORDER BY trade_date DESC LIMIT 60),
 cr AS (SELECT trade_date, ROW_NUMBER() OVER (ORDER BY trade_date) rn FROM cal),
 sealed AS (
 SELECT d.ts_code,d.trade_date,cr.rn FROM ts_raw_daily d
 JOIN ts_stk_limit l ON d.ts_code=l.ts_code AND d.trade_date=l.trade_date
 JOIN cr ON cr.trade_date=d.trade_date
 WHERE d.close>=l.up_limit-0.001),
 isl AS (
 SELECT ts_code,trade_date,rn, rn-ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date) grp FROM sealed),
 stk AS (SELECT ts_code,MAX(trade_date) last_d,COUNT(*) boards FROM isl GROUP BY ts_code,grp)
 SELECT CONCAT_WS('|',s.ts_code,s.boards,IFNULL(b.name,'-'))
 FROM stk s LEFT JOIN ts_stock_basic b ON b.ts_code=s.ts_code
 WHERE s.last_d='$D' ORDER BY s.boards DESC,s.ts_code LIMIT 3;" | sed 's/^/TOPBOARD|/'
Q "(SELECT CONCAT_WS('|','up',industry,ROUND(robust_avg_pct_chg,2),ROUND(up_ratio*100))
   FROM ts_industry_breadth_daily WHERE trade_date='$D' ORDER BY robust_avg_pct_chg DESC LIMIT 3)
   UNION ALL
   (SELECT CONCAT_WS('|','dn',industry,ROUND(robust_avg_pct_chg,2),ROUND(up_ratio*100))
   FROM ts_industry_breadth_daily WHERE trade_date='$D' ORDER BY robust_avg_pct_chg ASC LIMIT 3);" | sed 's/^/ITB|/'
"""


def decode(flags, direction, limit=None):
    if not flags:
        return "无明显命中"
    mp = FLAG_TEXT[direction]
    out = [mp.get(c, c) for c in flags.split(",") if c and not c.startswith("S7")]
    if limit:
        out = out[:limit]
    return "、".join(out) if out else "无"


def fetch():
    if LOCAL:
        base_cmd = ["bash", "-s"]
        max_attempts = 1
    else:
        ssh_opts = [
            "-i", KEY,
            "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ConnectTimeout=15",
            "-o", "ControlMaster=auto",
            "-o", f"ControlPath={os.path.expanduser('~/.ssh/cm-instock-%r@%h:%p')}",
            "-o", "ControlPersist=10m",
        ]
        base_cmd = ["ssh", *ssh_opts, HOST, "bash", "-s"]
        max_attempts = 4
    last_error = ""
    for attempt in range(1, max_attempts + 1):
        fetch_timeout = int(os.environ.get("INSTOCK_DIGEST_TIMEOUT", "600"))
        p = subprocess.run(
            base_cmd,
            input=REMOTE, text=True, capture_output=True, timeout=fetch_timeout)
        rows = {}
        for line in p.stdout.splitlines():
            if "|" not in line:
                continue
            tag, payload = line.split("|", 1)
            rows.setdefault(tag, []).append(payload.split("|"))
        if p.returncode == 0 and "ERR" not in rows and "D" in rows:
            return rows
        last_error = (
            f"rc={p.returncode} stdout={p.stdout[-300:]} "
            f"stderr={p.stderr[-300:]}"
        )
        if attempt < max_attempts:
            print(
                f"[retry] digest attempt={attempt}/{max_attempts}",
                file=sys.stderr,
            )
            time.sleep(3)
    raise RuntimeError(f"采集失败({max_attempts}次): {last_error}")


SENT_DIR = os.path.join(os.path.dirname(LOG), "sent")


def normalize_date(value):
    """Normalize YYYYMMDD/YYYY-MM-DD database output to YYYY-MM-DD."""
    value = (value or "").strip()
    if not value:
        return ""
    if "-" in value:
        return value[:10]
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}"


def gate_decision(rows, dry_run=False, force=False):
    """Decide whether a real Feishu report may be sent.

    Dry-run intentionally bypasses both date alignment and sent markers so
    manual report previews remain possible.
    """
    d = normalize_date(rows.get("D", [[""]])[0][0])
    raw_d = normalize_date(rows.get("RAW", [[""]])[0][0])
    sig_d = normalize_date(rows.get("SIG", [[""]])[0][0])

    if not d:
        return "error", d, raw_d, sig_d, "missing resonance date"
    if not dry_run and not (d == raw_d == sig_d):
        return (
            "stale", d, raw_d, sig_d,
            f"res={d} raw={raw_d or '-'} signal_stock={sig_d or '-'}",
        )

    marker = os.path.join(SENT_DIR, f"{d}.ok")
    if not dry_run and not force and os.path.exists(marker):
        return "sent", d, raw_d, sig_d, marker
    return "send", d, raw_d, sig_d, marker


def mark_sent(date_text):
    os.makedirs(SENT_DIR, exist_ok=True)
    marker = os.path.join(SENT_DIR, f"{date_text}.ok")
    with open(marker, "w", encoding="utf-8") as f:
        f.write(f"sent_at={datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n")
    return marker


def market_extra_lines(rows):
    """大盘增强分区（2026-11-30）。

    数据 tag 由 REMOTE 末尾的 SENT/VALPCT/MA250/AMT60/BREAK/STREAK/TOPBOARD/ITB
    提供。全部为只读聚合；任一 tag 缺失或格式异常时跳过对应行，
    由调用方整体 try/except 兜底，绝不影响原有共振日报主体。
    """
    out = []

    # 1) 真实涨跌停（sentiment 口径）+ 炸板（收盘=涨停价口径）+ 连板梯队
    sent = rows.get("SENT", [])
    if sent and len(sent[0]) >= 7:
        s = sent[0]
        lu, ld, one_up = s[4], s[5], s[6]
        line = f"真实涨跌停：涨停 {lu}（一字 {one_up}）、跌停 {ld}"
        brk = rows.get("BREAK", [])
        if brk and len(brk[0]) >= 3:
            touch, _sealed, broken = brk[0]
            try:
                rate = 100.0 * float(broken) / float(touch) if float(touch) else 0.0
                line += f"；炸板 {broken}（炸板率 {rate:.0f}%）"
            except (ValueError, ZeroDivisionError):
                line += f"；炸板 {broken}"
        stk = rows.get("STREAK", [])
        if stk and len(stk[0]) >= 5:
            maxb, ge2, ge3, _ge4, _sealed_n = stk[0]
            line += f"；最高 {maxb} 连板，2板+ {ge2} 家、3板+ {ge3} 家"
        tops = rows.get("TOPBOARD", [])
        if tops:
            tnames = []
            for t in tops[:2]:
                if len(t) >= 3 and t[2] and t[2] != "-":
                    tnames.append(f"{t[2]}{t[1]}板")
                elif len(t) >= 2:
                    tnames.append(f"{t[0].split('.')[0]}{t[1]}板")
            if tnames:
                line += "（" + "、".join(tnames) + "）"
        out.append(line + "。")

    # 2) 量能：60 日均量比 + 近 250 日成交额分位
    a60 = rows.get("AMT60", [])
    if a60 and len(a60[0]) >= 3:
        yi, r60, pct = a60[0]
        out.append(f"量能分位：成交 {yi} 亿，为60日均 {r60} 倍，"
                   f"处近250日成交额 {pct}% 分位。")

    # 3) 年线 MA250 偏离（8 指数全列）
    ma = {r[0]: r[1] for r in rows.get("MA250", []) if len(r) >= 2}
    if ma:
        bits = []
        for code in INDEX_ORDER:
            if code in ma:
                try:
                    bits.append(f"{INDEX_NAME.get(code, code)} {float(ma[code]):+.1f}%")
                except ValueError:
                    continue
        if bits:
            out.append("年线位置（收盘偏离MA250）：" + "、".join(bits) + "。")

    # 4) 估值分位：近 10 年 PE/PB（8 指数全列；科创50 历史不足 10 年，为自身区间）
    val = {r[0]: r for r in rows.get("VALPCT", []) if len(r) >= 5}
    if val:
        bits = []
        for code in INDEX_ORDER:
            r = val.get(code)
            if not r:
                continue
            # code, pe, pe_pct, pb, pb_pct
            bits.append(f"{INDEX_NAME.get(code, code)} {r[2]}/{r[4]}")
        if bits:
            note = "（科创50为2020年以来）" if "000688.SH" in val else ""
            out.append("估值分位 PE/PB（近10年%）" + note + "：" + "、".join(bits) + "。")

    # 5) 行业涨跌前三（稳健等权口径）
    itb = rows.get("ITB", [])
    ups = [r for r in itb if r and r[0] == "up" and len(r) >= 4]
    dns = [r for r in itb if r and r[0] == "dn" and len(r) >= 4]
    if ups or dns:
        def _it(r):
            try:
                return f"{r[1]} {float(r[2]):+.1f}%"
            except ValueError:
                return r[1]
        seg = []
        if ups:
            seg.append("领涨 " + "、".join(_it(r) for r in ups[:3]))
        if dns:
            seg.append("领跌 " + "、".join(_it(r) for r in dns[:3]))
        out.append("行业涨跌：" + "；".join(seg) + "。")

    if out:
        out.insert(0, "—— 情绪·估值·年线增强 ——")
    return out


def build(rows):
    d = rows["D"][0][0]
    ymd = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if "-" not in d else d
    idx = {r[0]: r for r in rows.get("IDX", [])}
    metrics = {r[0]: r[1:] for r in rows.get("MET", [])}

    def metric_line(code):
        m = metrics.get(code)
        if not m or len(m) < 9:
            return None
        pe, pb, ret20, dev20, dev60, net5, volume_ratio, top_score, top_label = m
        return (
            f"   摘要：PE {pe}/PB {pb}｜20日 {ret20}%｜"
            f"较MA20 {dev20}%/MA60 {dev60}%｜5日资金 {net5}亿｜"
            f"量比 {volume_ratio}｜顶部R {top_score} {top_label}"
        )

    idx_hist = {}
    for r in rows.get("IDXH", []):
        # code, date, close, amount（SQL 已按 code,date 升序）
        idx_hist.setdefault(r[0], []).append(
            (r[1], float(r[2]), float(r[3] or 0)))
    br = rows.get("BR", [["0"] * 6])[0]
    total, up, down, avg, lu, ld = br
    br2 = rows.get("BR2", [["0"] * 5])[0]
    big_up, small_up, flat_cnt, small_down, big_down = br2
    sb = rows.get("SB", [["0", "0", "0", "0", "-"]])[0]
    st = rows.get("ST", [["0", "0", "0", "0", "-"]])[0]
    mb, mt = rows.get("MKT", [["-", "-"]])[0]

    # 近 60 日宽度分位 + 量能（HIST 按日期升序，最后一行=当日）
    n_pct = n_avg = u_pct = None
    vol_txt = ""
    hist = rows.get("HIST", [])
    if hist:
        us = [int(x[1]) for x in hist]
        ns = [int(x[2]) for x in hist]
        n_today, u_today = ns[-1], us[-1]
        n_pct = 100.0 * sum(x <= n_today for x in ns) / len(ns)
        u_pct = 100.0 * sum(x <= u_today for x in us) / len(us)
        n_avg = sum(ns) / len(ns)
        amts = [float(x[3]) for x in hist]
        prev = amts[:-1]
        if prev:
            avg5 = sum(prev[-5:]) / min(5, len(prev[-5:]))
            avg20 = sum(prev[-20:]) / min(20, len(prev[-20:]))
            yi = amts[-1] / 1e5  # tushare amount 千元 -> 亿元
            r5, r20 = amts[-1] / avg5, amts[-1] / avg20

            def _vw(r):
                if r >= 1.20:
                    return "明显放量"
                if r <= 0.85:
                    return "明显缩量"
                if r < 0.97:
                    return "小幅缩量"
                if r > 1.03:
                    return "小幅放量"
                return "量能基本持平"

            vol_txt = (f"两市成交额约 {yi:.0f} 亿元，较前5日均 {r5*100-100:+.0f}%、"
                       f"较前20日均 {r20*100-100:+.0f}%，{_vw(r5 if abs(r5-1) > abs(r20-1) else r20)}。")

    # 一句话结论
    try:
        mbv = float(mb)
    except ValueError:
        mbv = None
    if int(sb[0]) > 0:
        headline = f"出现 {sb[0]} 只底部“关注”，可重点研究"
    elif int(sb[1]) > 0:
        headline = f"无正式“关注”，{sb[1]} 只“观察”，整体仍需等待"
    elif mbv is not None and mbv < 30:
        headline = "大盘逆风、无底部关注/观察，策略防守，下列仅为相对强势观察"
    else:
        headline = "底部机会不足，以观察为主"

    L = []
    L.append(f"📊 InStock 三层共振日报 {ymd}")
    L.append(f"【结论】{headline}。")
    L.append("")

    # 大盘
    L.append("【大盘指数】（日内位置 0=最低、100=最高；均线偏差负=价在均线下方）")
    style_pct = []
    for code in INDEX_ORDER:
        r = idx.get(code)
        if not r:
            continue
        _, close_s, pct_s, open_s, high_s, low_s, pre_s, amt_s, pe_s, pb_s, tr_s = r
        try:
            close_v = float(close_s)
            pct_v = float(pct_s)
            open_v, high_v, low_v, pre_v = map(float, (open_s, high_s, low_s, pre_s))
            arrow = "🔴" if pct_v < 0 else "🟢"
            gap = (open_v / pre_v - 1) * 100 if pre_v else 0.0
            amp = (high_v - low_v) / pre_v * 100 if pre_v else 0.0
            if high_v > low_v:
                pos = (close_v - low_v) / (high_v - low_v) * 100
                if pos <= 20:
                    pos_word = f"{pos:.0f}%（收近最低）"
                elif pos >= 80:
                    pos_word = f"{pos:.0f}%（收近最高）"
                else:
                    pos_word = f"{pos:.0f}%"
            else:
                pos_word = "-"
            amt_yi = float(amt_s) / 1e5  # 千元 -> 亿元
            vr_txt = ""
            hist = idx_hist.get(code, [])
            if len(hist) >= 2:
                prev_amts = [a for _, _, a in hist[:-1]]
                avg5a = sum(prev_amts[-5:]) / min(5, len(prev_amts[-5:]))
                if avg5a > 0:
                    vr_txt = f"，较5日均量{(amt_yi * 1e5 / avg5a - 1) * 100:+.0f}%"
            L.append(
                f"{arrow}{INDEX_NAME.get(code, code)} {close_s}（{pct_s}%）"
                f"｜开盘{gap:+.2f}% 振幅{amp:.2f}% 日内位置{pos_word}"
                f"｜成份成交{amt_yi:.0f}亿{vr_txt}")
            details = []
            if pe_s != "-" or pb_s != "-":
                val = []
                if pe_s != "-":
                    val.append(f"PE_TTM {pe_s}")
                if pb_s != "-":
                    val.append(f"PB {pb_s}")
                if tr_s != "-":
                    val.append(f"换手 {tr_s}%")
                details.append("、".join(val))
            closes = [c for _, c, _ in hist]
            ma_bits = []
            for n in (5, 20, 60):
                if len(closes) >= n:
                    ma = sum(closes[-n:]) / n
                    dev = (close_v / ma - 1) * 100
                    ma_bits.append(f"MA{n} {dev:+.1f}%")
            if ma_bits:
                details.append("相对" + "、".join(ma_bits))
            if details:
                L.append("   " + "｜".join(details))
            style_pct.append((pct_v, INDEX_NAME.get(code, code)))
        except (ValueError, ZeroDivisionError):
            L.append(f"{arrow}{INDEX_NAME.get(code, code)} {close_s}（{pct_s}%）")
    if len(style_pct) >= 2:
        hi = max(style_pct)
        lo = min(style_pct)
        spread = hi[0] - lo[0]
        style_word = "权重抗跌、成长领跌" if hi[0] > -1 and lo[0] < -3 else "普跌、风格分化不大"
        L.append(f"风格：{hi[1]}最抗跌（{hi[0]:+.2f}%），{lo[1]}最弱（{lo[0]:+.2f}%），"
                 f"极差 {spread:.2f}pct；{style_word}。")
    try:
        red_rate = int(up) / int(total) * 100
        rate_txt = f"，红盘率 {red_rate:.1f}%"
    except (ValueError, ZeroDivisionError):
        rate_txt = ""
    L.append(
        f"市场宽度：{up} 家上涨 / {down} 家下跌{rate_txt}，全市场均值 {avg}%；"
        f"涨超9.5% {lu} 家、跌超9.5% {ld} 家。")
    L.append(
        f"涨跌分布：涨>5% {big_up} 家、0~5% {small_up} 家、平盘 {flat_cnt} 家、"
        f"-5%~0 {small_down} 家、跌>5% {big_down} 家。")
    if n_pct is not None:
        if n_pct >= 90:
            n_word = f"处近60日最高区间（{n_pct:.0f}%分位，日均仅{n_avg:.0f}家），属跌停/大跌潮、情绪恐慌"
        elif n_pct >= 70:
            n_word = f"处近60日偏多区间（{n_pct:.0f}%分位，日均{n_avg:.0f}家）"
        else:
            n_word = f"处近60日中等及以下（{n_pct:.0f}%分位，日均{n_avg:.0f}家）"
        u_word = "偏少" if (u_pct is not None and u_pct <= 25) else "中等"
        L.append(f"情绪极值：大跌家数{n_word}；大涨家数处于{u_word}水平。")
    if vol_txt:
        L.append(f"量能：{vol_txt}")
    if mbv is not None and mbv < 30:
        L.append(f"大盘层 M：底部 {mb} / 顶部 {mt}；M<30 为逆风，"
                 "按规则“关注”会被封顶为“观察”、置信度调低。")
    # 大盘增强分区（2026-11-30）：真实涨跌停/炸板/连板/估值分位/年线/量能分位/行业。
    # 整体容错：即使增强查询异常，也不影响原有共振日报主体生成与发送。
    try:
        _extra = market_extra_lines(rows)
        if _extra:
            L.extend(_extra)
    except Exception as _e:  # noqa: BLE001
        L.append(f"（大盘增强指标暂不可用：{type(_e).__name__}）")
    L.append("")

    # ========== 一、行业层：先选赛道 ==========
    L.append("【一、行业层｜先判断能不能做】")
    indd_b = next((x for x in rows.get("INDD", []) if x[0] == "bottom"), None)
    indd_t = next((x for x in rows.get("INDD", []) if x[0] == "top"), None)
    if indd_b:
        _, bc, bo, ba, bt, bmax = indd_b
        L.append(f"底部行业：关注 {bc}、观察 {bo}、回避 {ba}（共 {bt} 个，最高 {bmax} 分）。")
    if indd_t:
        _, tc, to, ta, tt, tmax = indd_t
        L.append(f"顶部风险行业：风险关注 {tc}、观察 {to}、回避 {ta}"
                 f"（共 {tt} 个，最高 {tmax} 分）；这里的“关注”是风险关注，不是买入。")

    def _ind_line(r, direction):
        name, score, label, flags, avg, pe, n = r[:7]
        extra = []
        if avg != "-":
            extra.append(f"板块均涨 {avg}%")
        if pe != "-":
            extra.append(f"中位PE {pe}")
        if n != "-":
            extra.append(f"{n}只")
        suffix = f"（{'，'.join(extra)}）" if extra else ""
        return f"• {name} {score}分/{label}{suffix}：{decode(flags, direction, 4)}"

    inds = rows.get("IND", [])
    if inds:
        L.append("相对抗跌/低位方向：")
        for r in inds[:5]:
            L.append(_ind_line(r, "bottom"))
    indt = rows.get("INDT", [])
    if indt:
        L.append("高位/走弱风险方向：")
        for r in indt[:5]:
            L.append(_ind_line(r, "top"))

    strong_ind = []
    for r in inds:
        try:
            if r[2] in ("关注", "观察") and float(r[1]) >= 50:
                strong_ind.append(r[0])
        except (ValueError, IndexError):
            pass
    if mbv is not None and mbv < 30:
        L.append(f"行业结论：大盘 M={mb} 逆风，即使 {len(strong_ind)} 个行业进入底部"
                 "关注/观察，也只按局部防御或观察处理，不构成板块性进攻信号。")
    elif not strong_ind:
        L.append("行业结论：无行业达到底部关注/观察线，行业层不支持主动选股。")
    else:
        L.append("行业结论：可跟踪方向为 " + "、".join(strong_ind[:5]) +
                 "；但仍需龙头资金、企稳或反转确认，不等于直接买入。")
    L.append("")

    # ========== 二、龙头层：只看强行业中的龙头 ==========
    leads = rows.get("LEAD", [])
    if leads:
        s_short = {"S1": "相对超跌", "S3": "均线企稳", "S4": "资金流入",
                   "S5": "缩量企稳", "S6": "超卖反转"}
        L.append("【二、龙头层｜再看龙头是否确认】（按行业底部分、个股R排序）")

        def _lead_key(r):
            try:
                iib = float(r[8])
                iit = float(r[17])
                rs = float(r[5])
            except (ValueError, IndexError):
                return (0, 0, 0)
            return (1 if iit < 70 else 0, iib, rs)

        for r in sorted(leads, key=_lead_key, reverse=True):
            (code, name, pct, pe, mv, R, label, m, ii, s, sf,
             tR, tlabel, tf, ind_name, ib_label, it_label, it_score) = r
            try:
                ar = "🔴" if float(pct) < 0 else "🟢"
            except ValueError:
                ar = "•"
            try:
                iib_v, iit_v = float(ii), float(it_score)
            except ValueError:
                iib_v = iit_v = -1
            if iit_v >= 70 or it_label == "关注":
                verdict = "行业处顶部/走弱风险区"
            elif mbv is not None and mbv < 30 and iib_v < 50:
                verdict = "行业未确认+大盘逆风"
            elif mbv is not None and mbv < 30 and iib_v >= 50:
                verdict = "行业局部抗跌，大盘逆风仅观察"
            elif iib_v >= 50 and ib_label in ("关注", "观察"):
                verdict = "行业底部占优，待个股确认"
            else:
                verdict = "行业未形成底部共振"
            L.append(f"{ar}{name}（{code}）{pct}%｜{ind_name}｜{verdict}｜"
                     f"PE {pe}、{mv}亿｜底部R={R} {label}（I{ii}/S{s}）")
            present = {c for c in (sf or "").split(",") if c}
            hit = decode(sf, "bottom", 3) if sf else "无估值/趋势命中"
            miss = "、".join(t for k, t in s_short.items() if k not in present)
            line2 = f"   已命中：{hit}"
            if miss:
                line2 += f"；未触发：{miss}"
            L.append(line2)
            try:
                if float(tR) >= 40 or tlabel in ("关注", "观察"):
                    L.append(f"   ⚠ 顶部风险 R={tR} {tlabel}：{decode(tf, 'top', 3)}")
            except ValueError:
                pass
        L.append("")

    # ========== 三、个股层：行业/龙头不确认则不推票 ==========
    L.append("【三、个股层｜行业和龙头不成立则不展开推荐】")
    L.append(f"全市场底部：关注 {sb[0]}、观察 {sb[1]}、回避 {sb[2]}、"
             f"证据不足 {sb[3]}，最高 {sb[4]} 分；关注线 R≥70 且 M/I/S 均≥50。")
    actionable = []
    for r in rows.get("CAND", []):
        if len(r) >= 5 and r[4] in ("关注", "观察"):
            actionable.append(r)
    if int(sb[0]) + int(sb[1]) > 0 and actionable:
        L.append("进入关注/观察的个股（仍需核对行业与龙头地位，非买入指令）：")
        for i, r in enumerate(actionable[:5], 1):
            code, name, ind, R, label, conf, m, ii, s, iflags, sflags = r
            L.append(f"{i}. {name}（{code}）{ind}｜R={R}，{label}/{conf}，M{m}/I{ii}/S{s}")
            L.append(f"   行业：{decode(iflags, 'bottom', 3)}")
            L.append(f"   个股：{decode(sflags, 'bottom', 4)}")
            if i <= 3:
                summary_line = metric_line(code)
                if summary_line:
                    L.append(summary_line)
    else:
        L.append("结论：今日无个股进入关注/观察；行业层以防御和顶部风险为主，"
                 "龙头池也未出现“强行业 + 资金/企稳/反转”共振，因此不输出个股推荐。")
        if mbv is not None and mbv < 30:
            L.append("转强观察条件：大盘 M 回升至 30 以上、底部强势行业数量扩散且 I≥50，"
                     "龙头出现 S4 资金流入、S5 缩量企稳或 S6 超卖反转。")
    L.append("")

    # 顶部风险股（仅风险提示）
    L.append("【四、顶部风险股｜仅风险提示，非推荐】")
    for i, r in enumerate(rows.get("RISK", [])[:3], 1):
        code, name, ind, R, label, m, ii, s, iflags, sflags = r
        L.append(f"{i}. {name}（{code}）{ind}｜顶部 R={R} {label}，"
                 f"行业：{decode(iflags, 'top', 3)}；个股：{decode(sflags, 'top', 3)}")
        summary_line = metric_line(code)
        if summary_line:
            L.append(summary_line)
    L.append("")
    L.append("数据为策略规则化结果，仅供研究，不构成投资建议。")
    return "\n".join(L)


def send(text):
    if os.environ.get("DRY_RUN") == "1":
        print(text)
        return
    with open(FEISHU_FILE, "r", encoding="utf-8") as f:
        webhook = f.read().strip()
    body = json.dumps(
        {"msg_type": "text", "content": {"text": text}},
        ensure_ascii=False).encode("utf-8")
    req = __import__("urllib.request", fromlist=["Request"]).Request(
        webhook, data=body,
        headers={"Content-Type": "application/json; charset=utf-8"})
    resp = __import__("urllib.request", fromlist=["urlopen"]).urlopen(
        req, timeout=20).read().decode("utf-8")
    if '"code":0' not in resp:
        raise RuntimeError(f"feishu failed: {resp}")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"\n===== {datetime.datetime.now():%F %T} =====\n{text}\n")
    print("[feishu] rich digest sent")


if __name__ == "__main__":
    try:
        rows = fetch()
        dry_run = os.environ.get("DRY_RUN") == "1"
        force = os.environ.get("FORCE_SEND") == "1"
        decision, report_date, raw_d, sig_d, detail = gate_decision(
            rows, dry_run=dry_run, force=force)

        if decision == "error":
            raise RuntimeError(detail)
        if decision == "stale":
            print(f"[stale-skip] {detail}", file=sys.stderr)
            sys.exit(3)
        if decision == "sent":
            print(f"[already-sent] {report_date} marker={detail}")
            sys.exit(0)

        send(build(rows))
        if not dry_run:
            marker = mark_sent(report_date)
            print(f"[sent-marker] {marker}")
    except SystemExit:
        raise
    except Exception as e:
        print(f"[digest-error] {e}", file=sys.stderr)
        sys.exit(1)
