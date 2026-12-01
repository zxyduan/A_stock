SELECT '北交所' AS board, COUNT(DISTINCT code) n FROM cn_stock_spot WHERE code LIKE '8%' OR code LIKE '4%'
UNION ALL SELECT '科创板', COUNT(DISTINCT code) FROM cn_stock_spot WHERE code LIKE '688%'
UNION ALL SELECT '沪深其他', COUNT(DISTINCT code) FROM cn_stock_spot WHERE code NOT LIKE '8%' AND code NOT LIKE '4%' AND code NOT LIKE '688%';
