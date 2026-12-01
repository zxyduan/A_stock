#!/bin/bash
# 扩池幂等复核 + 512890 分红探测（2026-11-30）。临时启用3只，backfill 不推送，结束即停用。
set -u
JOB_C=/data/InStock/instock/cache/tushare_jobs
TOKEN=/data/InStock/instock/cache/tushare_jobs/tushare_token.txt
SRC=watchlist_expand_dividend_20261130.csv
CODES=515080.SH,601939.SH,000983.SZ
DSTART=20261124
DEND=20261127

docker exec -i -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock python3 - <<'PY'
import db
c=db.get_conn(); cur=c.cursor()
cur.execute("UPDATE cfg_watchlist SET enabled=1 WHERE ts_code IN ('515080.SH','601939.SH','000983.SZ')")
c.commit(); print("temp enabled rows:", cur.rowcount); c.close()
PY

checksum() {
  docker exec -i -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock python3 - <<'PY'
import db
c=db.get_conn()
r=db.query(c,"""SELECT COUNT(*),
  ROUND(COALESCE(SUM(close_qfq*1000000),0),0),
  ROUND(COALESCE(SUM(support_1_dist*1000000),0),0),
  SUM(state='NEAR'),SUM(state='TOUCH_STABLE'),SUM(state='BREAK_DOWN'),
  SUM(state='RECLAIM'),SUM(state='TREND_WEAK'),SUM(state='NONE'),
  SUM(dividend_info IS NOT NULL)
  FROM watch_signal_daily
  WHERE ts_code IN ('515080.SH','601939.SH','000983.SZ')
    AND trade_date BETWEEN '2026-11-24' AND '2026-11-27'""")
print("checksum(count,sumclose,sumdist,NEAR,TOUCH,BREAK,RECLAIM,WEAK,NONE,divnotnull)=", r[0])
c.close()
PY
}

echo "== before =="; checksum
for i in 1 2; do
  echo "== rebuild #$i =="
  docker exec -i -e TUSHARE_TOKEN_FILE="$TOKEN" -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock \
    python3 build_watch_daily.py --start $DSTART --end $DEND --codes $CODES 2>&1 | tail -4
  checksum
done

echo "== 512890 fund_div probe =="
docker exec -i -e TUSHARE_TOKEN_FILE="$TOKEN" -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock python3 - <<'PY'
import os, tushare as ts
tok=open(os.environ['TUSHARE_TOKEN_FILE']).read().strip()
pro=ts.pro_api(tok)
for api,kw in [("fund_div",dict(ts_code="512890.SH")),
               ("fund_div",dict(ts_code="512890.SH",fields="ts_code,ann_date,div_proc,div_cash")),
               ("fund_basic",dict(ts_code="512890.SH"))]:
    try:
        df=getattr(pro,api)(**kw)
        print(api, kw.get("fields","*"), "rows=", 0 if df is None else len(df))
        if df is not None and len(df):
            print(df.head(3).to_string())
    except Exception as e:
        print(api, "ERR", repr(e)[:200])
PY

docker exec -i -e PYTHONIOENCODING=utf-8 -w "$JOB_C" InStock python3 - <<PY
import db
c=db.get_conn(); cur=c.cursor()
cur.execute("UPDATE cfg_watchlist SET enabled=0 WHERE src_file=%s", ("$SRC",))
c.commit()
n=db.query(c,"SELECT COUNT(*) FROM cfg_watchlist WHERE enabled=1")[0][0]
print("disabled batch; enabled total =", n)
c.close()
PY
echo "IDEM_DONE"
