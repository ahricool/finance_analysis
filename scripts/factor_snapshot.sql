-- Run with psql -X -q -v ON_ERROR_STOP=1 on a read-only FA connection. No current-member join.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '60s';
SET LOCAL timezone = 'UTC';
COPY (
    WITH observed AS MATERIALIZED (
        SELECT market, instrument_id, code, trade_date, generated_at, market_regime
        FROM trend_following_snapshot
        WHERE trend_period = 10 AND trade_date BETWEEN '2026-11-04' AND '2026-12-11'
          AND (generated_at AT TIME ZONE CASE market WHEN 'CN' THEN 'Asia/Shanghai' ELSE 'America/New_York' END)::date = trade_date
          AND left(md5(code), 1) < CASE market WHEN 'CN' THEN '2' ELSE '8' END
    ), pool AS (SELECT DISTINCT market, instrument_id, code FROM observed)
    SELECT p.market,p.code,b.date,b.open,b.high,b.low,b.close,b.volume,b.data_source,o.generated_at,o.market_regime
    FROM pool p JOIN stock_daily b USING (instrument_id)
    LEFT JOIN observed o ON o.instrument_id=p.instrument_id AND o.trade_date=b.date
    WHERE b.date BETWEEN '2026-07-01' AND '2026-12-11'
    ORDER BY p.market,p.code,b.date
) TO STDOUT WITH CSV HEADER;
COMMIT;
